from __future__ import annotations

import base64
import json
import threading
import time
import unittest
from http.cookiejar import Cookie, CookieJar
from types import SimpleNamespace
from unittest.mock import Mock, patch

from adapters import chatgpt_http_transport
from core.app_models import MailAccount
from engines.protocol_login_core import (
    ProtocolLoginCancelled,
    ProtocolLoginError,
    export_storage_state_json,
    login_account_via_protocol,
    login_session,
    refresh_session_via_cookies,
)
from engines.register_worker import AccountFatalError, OpenAIRegisterPayLinkWorker
from core.task_control import TaskCancelledError


def _fake_jwt(exp: int, account_id: str = "acct_test_123", email: str = "user@example.com") -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps(
            {
                "exp": exp,
                "https://api.openai.com/auth": {"chatgpt_account_id": account_id},
                "https://api.openai.com/profile": {"email": email},
            }
        ).encode()
    ).decode().rstrip("=")
    return f"{header}.{payload}.sig"


class _FakeCookieJar:
    """Minimal cookie container exposing a stdlib CookieJar on `.jar` + `.set()`."""

    def __init__(self) -> None:
        self.jar = CookieJar()

    def set(self, name: str, value: str, domain: str = ".chatgpt.com", path: str = "/") -> None:
        c = Cookie(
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
        self.jar.set_cookie(c)

    def __iter__(self):
        return iter(self.jar)


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        *,
        json_body: dict | None = None,
        text: str = "",
        headers: dict[str, str] | None = None,
        url: str = "",
    ) -> None:
        self.status_code = status_code
        self._json_body = json_body
        self.text = json.dumps(json_body) if json_body is not None else text
        self.headers = dict(headers or {})
        self.url = url

    def json(self):
        if self._json_body is not None:
            return self._json_body
        return json.loads(self.text)


class _FakeHttpSession:
    def __init__(self, routes: list[tuple[str, str, callable]]) -> None:
        self.headers = {"user-agent": "Mozilla/5.0 Chrome/146.0.0.0"}
        self.cookies = _FakeCookieJar()
        self.calls: list[tuple[str, str, object]] = []
        self._routes = routes
        self.closed = False

    def _dispatch(self, method: str, url: str, data=None, **kwargs):
        self.calls.append((method, url, data))
        for m, pattern, handler in self._routes:
            if m == method and pattern in url:
                return handler(self, url, data, kwargs)
        raise AssertionError(f"Unexpected HTTP call: {method} {url}")

    def get(self, url: str, **kwargs):
        return self._dispatch("GET", url, None, **kwargs)

    def post(self, url: str, data=None, **kwargs):
        return self._dispatch("POST", url, data, **kwargs)

    def close(self) -> None:
        self.closed = True


class ProtocolLoginCoreTests(unittest.TestCase):
    def test_export_storage_state_json_outputs_playwright_cookie_schema(self):
        http = _FakeHttpSession([])
        http.cookies.set("__Host-usc_abc", "val1", domain="auth.openai.com", path="/")
        http.cookies.set("__Secure-next-auth.session-token", "tok1", domain=".chatgpt.com", path="/")
        raw = export_storage_state_json(http)
        parsed = json.loads(raw)
        self.assertIn("cookies", parsed)
        self.assertEqual(parsed["origins"], [])
        names = {c["name"]: c for c in parsed["cookies"]}
        self.assertIn("__Host-usc_abc", names)
        self.assertEqual(names["__Host-usc_abc"]["domain"], "auth.openai.com")
        self.assertTrue(names["__Host-usc_abc"]["httpOnly"])
        self.assertTrue(names["__Host-usc_abc"]["secure"])

    def test_export_storage_state_sanitizes_host_prefix_cookies(self):
        http = _FakeHttpSession([])
        # Simulate curl_cffi cookies where __Host-* got a leading-dot or fallback domain
        http.cookies.set("__Host-next-auth.csrf-token", "csrfv", domain=".chatgpt.com", path="/api")
        http.cookies.set("__Host-unified_session_manifest", "manv", domain=".chatgpt.com", path="/")
        http.cookies.set("__Host-usc_123", "uscv", domain="", path="/")
        parsed = json.loads(export_storage_state_json(http))
        by_name = {c["name"]: c for c in parsed["cookies"]}
        self.assertEqual(by_name["__Host-next-auth.csrf-token"]["domain"], "chatgpt.com")
        self.assertEqual(by_name["__Host-next-auth.csrf-token"]["path"], "/")
        self.assertTrue(by_name["__Host-next-auth.csrf-token"]["secure"])
        self.assertEqual(by_name["__Host-unified_session_manifest"]["domain"], "auth.openai.com")
        self.assertEqual(by_name["__Host-usc_123"]["domain"], "auth.openai.com")

    def test_complete_totp_challenge_defers_wait_only_when_same_step(self):
        from engines.protocol_login_core.protocol_login import _complete_totp_challenge

        slept: list[float] = []
        traced: list[str] = []

        def make_http():
            return _FakeHttpSession([
                ("GET", "/mfa-challenge/fac_1", lambda s, u, d, k: _FakeResponse(200, text="ok")),
                ("POST", "/api/accounts/mfa/issue_challenge", lambda s, u, d, k: _FakeResponse(200, json_body={"ok": True})),
                ("POST", "/api/accounts/mfa/verify", lambda s, u, d, k: _FakeResponse(200, json_body={"continue_url": "https://chatgpt.com/"})),
            ])

        # 1) Step already advanced (avoid={100}, now is step 101) -> ZERO sleep
        with patch("engines.protocol_login_core.protocol_login.time.time", return_value=3035.0), patch(
            "engines.protocol_login_core.protocol_login.time.sleep", side_effect=slept.append
        ):
            _complete_totp_challenge(
                "Mozilla/5.0",
                make_http(),
                "fac_1",
                "JBSWY3DPEHPK3PXP",
                "https://auth.openai.com/mfa-challenge/fac_1",
                say=traced.append,
                avoid_totp_steps={100},
            )
        self.assertEqual(slept, [])
        self.assertFalse(any("等待下一个" in m for m in traced))

        # 2) Still in the same 30s step (avoid={100}, now=3025.0 -> 5.5s left) -> waits only remaining time
        now_clock = [3025.0]
        now_mono = [1000.0]

        def fake_time():
            return now_clock[0]

        def fake_monotonic():
            return now_mono[0]

        def fake_sleep(sec):
            slept.append(sec)
            now_clock[0] += sec
            now_mono[0] += sec

        with patch("engines.protocol_login_core.protocol_login.time.time", side_effect=fake_time), patch(
            "engines.protocol_login_core.protocol_login.time.monotonic", side_effect=fake_monotonic
        ), patch("engines.protocol_login_core.protocol_login.time.sleep", side_effect=fake_sleep):
            _complete_totp_challenge(
                "Mozilla/5.0",
                make_http(),
                "fac_1",
                "JBSWY3DPEHPK3PXP",
                "https://auth.openai.com/mfa-challenge/fac_1",
                say=traced.append,
                avoid_totp_steps={100},
            )
        self.assertGreater(sum(slept), 5.0)
        self.assertLess(sum(slept), 6.5)
        self.assertTrue(any("等待下一个 2FA 时间窗口" in m for m in traced))

    def test_refresh_session_via_cookies_strips_stale_cf_and_handles_choose_account(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 86400 * 7)
        captured_http: list[_FakeHttpSession] = []

        def make_http(*_args, **_kwargs):
            def on_select(sess, _url, data, _kw):
                payload = json.loads(data)
                self.assertEqual(payload["session_id"], "us_1234567890abcdef")
                return _FakeResponse(
                    200,
                    json_body={"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ok"},
                )

            def on_callback(sess, _url, _data, _kw):
                sess.cookies.set("__Secure-next-auth.session-token", "fresh-session-cookie", domain=".chatgpt.com")
                return _FakeResponse(302, headers={"location": "https://chatgpt.com/"})

            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                (
                    "POST",
                    "/api/auth/signin/openai",
                    lambda s, u, d, k: _FakeResponse(
                        200,
                        json_body={"url": "https://auth.openai.com/oauth/authorize?client_id=test"},
                    ),
                ),
                (
                    "GET",
                    "/oauth/authorize",
                    lambda s, u, d, k: _FakeResponse(
                        302,
                        headers={"location": "https://auth.openai.com/choose-an-account?auth_page=1"},
                    ),
                ),
                (
                    "GET",
                    "/choose-an-account",
                    lambda s, u, d, k: _FakeResponse(
                        200,
                        text='<html>{"session_id":"us_1234567890abcdef"}</html>',
                        url="https://auth.openai.com/choose-an-account?auth_page=1",
                    ),
                ),
                ("POST", "/api/accounts/session/select", on_select),
                ("GET", "/api/auth/callback/openai", on_callback),
                ("GET", "https://chatgpt.com/api/auth/session", lambda s, u, d, k: _FakeResponse(
                    200,
                    json_body={"accessToken": fresh_jwt, "user": {"email": "u@icloud.com"}, "expires": "2027-01-01T00:00:00Z"},
                )),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            sess = _FakeHttpSession(routes)
            captured_http.append(sess)
            return sess

        storage_state = json.dumps(
            {
                "cookies": [
                    {"name": "__Host-usc_abc", "value": "valid-auth", "domain": "auth.openai.com", "path": "/"},
                    {"name": "cf_clearance", "value": "stale-cf", "domain": ".openai.com", "path": "/"},
                    {"name": "__cf_bm", "value": "stale-bm", "domain": ".chatgpt.com", "path": "/"},
                    {"name": "__Secure-next-auth.session-token", "value": "expired-nextauth", "domain": ".chatgpt.com", "path": "/"},
                    {"name": "oai-did", "value": "did-12345", "domain": ".chatgpt.com", "path": "/"},
                ]
            }
        )
        result = refresh_session_via_cookies(
            storage_state,
            email="u@icloud.com",
            session_factory=make_http,
        )
        self.assertEqual(result["access_token"], fresh_jwt)
        self.assertIn("storage_state_json", result)
        self.assertIn("session_json", result)
        # Ensure stale CF cookies were NOT injected into the HTTP session
        cookie_names = {c.name for c in captured_http[0].cookies.jar}
        self.assertNotIn("cf_clearance", cookie_names)
        self.assertNotIn("__cf_bm", cookie_names)
        self.assertIn("__Host-usc_abc", cookie_names)
        self.assertTrue(captured_http[0].closed)

    def test_refresh_session_extracts_unified_session_id_from_manifest_cookie(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 86400 * 7)
        manifest_hdr = base64.urlsafe_b64encode(b'{"alg":"ES256"}').decode().rstrip("=")
        manifest_body = base64.urlsafe_b64encode(
            json.dumps({"version": 3, "sessions": [{"cookie_id": "abc", "unified_session_id": "us_manifest_999"}]}).encode()
        ).decode().rstrip("=")
        manifest_jwt = f"{manifest_hdr}.{manifest_body}.sig"

        def make_http(*_args, **_kwargs):
            def on_select(sess, _url, data, _kw):
                self.assertEqual(json.loads(data)["session_id"], "us_manifest_999")
                return _FakeResponse(
                    200,
                    json_body={"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ok"},
                )

            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                ("POST", "/api/auth/signin/openai", lambda s, u, d, k: _FakeResponse(200, json_body={"url": "https://auth.openai.com/oauth/authorize"})),
                ("GET", "/oauth/authorize", lambda s, u, d, k: _FakeResponse(302, headers={"location": "https://auth.openai.com/choose-an-account"})),
                ("GET", "/choose-an-account", lambda s, u, d, k: _FakeResponse(200, text="<html>choose account</html>", url="https://auth.openai.com/choose-an-account")),
                ("POST", "/api/accounts/session/select", on_select),
                ("GET", "/api/auth/callback/openai", lambda s, u, d, k: _FakeResponse(302, headers={"location": "https://chatgpt.com/"})),
                ("GET", "https://chatgpt.com/api/auth/session", lambda s, u, d, k: _FakeResponse(200, json_body={"accessToken": fresh_jwt})),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            return _FakeHttpSession(routes)

        storage_state = json.dumps(
            {
                "cookies": [
                    {"name": "__Host-usc_abc", "value": "val", "domain": "auth.openai.com", "path": "/"},
                    {"name": "__Host-unified_session_manifest", "value": manifest_jwt, "domain": "auth.openai.com", "path": "/"},
                ]
            }
        )
        res = refresh_session_via_cookies(storage_state, session_factory=make_http)
        self.assertEqual(res["access_token"], fresh_jwt)

    def test_refresh_session_extracts_unified_session_id_from_v2_usc_cookie(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 86400 * 7)
        hdr = base64.urlsafe_b64encode(b'{"alg":"ES256"}').decode().rstrip("=")
        manifest_body = base64.urlsafe_b64encode(
            json.dumps({"names": ["usc_v2test"]}).encode()
        ).decode().rstrip("=")
        usc_body = base64.urlsafe_b64encode(
            json.dumps({"encrypted_authenticated_data": "us_v2_session_888"}).encode()
        ).decode().rstrip("=")
        manifest_jwt = f"{hdr}.{manifest_body}.sig"
        usc_jwt = f"{hdr}.{usc_body}.sig"

        def make_http(*_args, **_kwargs):
            def on_select(sess, _url, data, _kw):
                self.assertEqual(json.loads(data)["session_id"], "us_v2_session_888")
                return _FakeResponse(
                    200,
                    json_body={"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ok"},
                )

            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                ("POST", "/api/auth/signin/openai", lambda s, u, d, k: _FakeResponse(200, json_body={"url": "https://auth.openai.com/oauth/authorize"})),
                ("GET", "/oauth/authorize", lambda s, u, d, k: _FakeResponse(302, headers={"location": "https://auth.openai.com/choose-an-account"})),
                ("GET", "/choose-an-account", lambda s, u, d, k: _FakeResponse(200, text="<html>choose account</html>", url="https://auth.openai.com/choose-an-account")),
                ("POST", "/api/accounts/session/select", on_select),
                ("GET", "/api/auth/callback/openai", lambda s, u, d, k: _FakeResponse(302, headers={"location": "https://chatgpt.com/"})),
                ("GET", "https://chatgpt.com/api/auth/session", lambda s, u, d, k: _FakeResponse(200, json_body={"accessToken": fresh_jwt})),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            return _FakeHttpSession(routes)

        # Case 1: v2 unified_session_manifest + .auth.openai.com usc_* cookie
        storage_state = json.dumps(
            {
                "cookies": [
                    {"name": "usc_v2test", "value": usc_jwt, "domain": ".auth.openai.com", "path": "/"},
                    {"name": "unified_session_manifest", "value": manifest_jwt, "domain": ".auth.openai.com", "path": "/"},
                ]
            }
        )
        res = refresh_session_via_cookies(storage_state, session_factory=make_http)
        self.assertEqual(res["access_token"], fresh_jwt)

        # Case 2: Only .auth.openai.com usc_* cookie present (jar scan fallback)
        storage_state_only_usc = json.dumps(
            {
                "cookies": [
                    {"name": "usc_v2test", "value": usc_jwt, "domain": ".auth.openai.com", "path": "/"},
                ]
            }
        )
        res2 = refresh_session_via_cookies(storage_state_only_usc, session_factory=make_http)
        self.assertEqual(res2["access_token"], fresh_jwt)

    def test_refresh_session_via_cookies_rejects_expired_jwt(self):
        expired_jwt = _fake_jwt(int(time.time()) - 3600)

        def make_http(*_args, **_kwargs):
            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                ("POST", "/api/auth/signin/openai", lambda s, u, d, k: _FakeResponse(200, json_body={"url": "https://chatgpt.com/"})),
                ("GET", "https://chatgpt.com/api/auth/session", lambda s, u, d, k: _FakeResponse(200, json_body={"accessToken": expired_jwt})),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            return _FakeHttpSession(routes)

        storage_state = json.dumps(
            {"cookies": [{"name": "__Host-usc_abc", "value": "v", "domain": "auth.openai.com", "path": "/"}]}
        )
        with self.assertRaisesRegex(ProtocolLoginError, "已过期"):
            refresh_session_via_cookies(storage_state, session_factory=make_http)

    def test_login_session_supports_password_plus_email_otp_without_totp_or_sentinel(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 86400 * 7)
        otp_called: list[float] = []

        def fake_otp_provider(min_ts: float) -> str:
            otp_called.append(min_ts)
            return "654321"

        def make_http(*_args, **_kwargs):
            def on_otp_validate(sess, _url, data, _kw):
                self.assertEqual(json.loads(data)["code"], "654321")
                return _FakeResponse(200, json_body={"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ok"})

            def on_callback(sess, _url, _data, _kw):
                sess.cookies.set("__Secure-next-auth.session-token", "new-sess", domain=".chatgpt.com")
                return _FakeResponse(302, headers={"location": "https://chatgpt.com/"})

            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                ("POST", "/api/auth/signin/openai", lambda s, u, d, k: _FakeResponse(200, json_body={"url": "https://auth.openai.com/oauth/authorize?client_id=test"})),
                ("GET", "/oauth/authorize", lambda s, u, d, k: _FakeResponse(302, headers={"location": "https://auth.openai.com/log-in"})),
                ("GET", "/log-in", lambda s, u, d, k: _FakeResponse(200, text="login", url="https://auth.openai.com/log-in")),
                ("POST", "/api/accounts/authorize/continue", lambda s, u, d, k: _FakeResponse(200, json_body={"continue_url": "https://auth.openai.com/log-in/password"})),
                ("POST", "/api/accounts/password/verify", lambda s, u, d, k: _FakeResponse(200, json_body={"continue_url": "https://auth.openai.com/email-verification"})),
                ("POST", "/api/accounts/email-otp/validate", on_otp_validate),
                ("GET", "/api/auth/callback/openai", on_callback),
                ("GET", "https://chatgpt.com/api/auth/session", lambda s, u, d, k: _FakeResponse(
                    200,
                    json_body={"accessToken": fresh_jwt, "user": {"email": "u@icloud.com"}},
                )),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            return _FakeHttpSession(routes)

        result = login_session(
            "u@icloud.com",
            "MySecretPass123!",
            "",  # No TOTP secret
            session_factory=make_http,
            email_otp_provider=fake_otp_provider,
            retry_count=0,
        )
        self.assertEqual(result["access_token"], fresh_jwt)
        self.assertEqual(len(otp_called), 1)
        self.assertIn("storage_state_json", result)

    def test_worker_login_only_uses_protocol_login_without_playwright(self):
        account = MailAccount(
            email="proto@icloud.com",
            password="",
            client_id="",
            refresh_token="",
            raw="proto@icloud.com",
            openai_password="Pass123!",
        )
        proxy = SimpleNamespace(chain_url="http://127.0.0.1:7890", dynamic_proxy="", local_proxy="")
        worker = OpenAIRegisterPayLinkWorker(
            account,
            "无卡长链接 DE/EUR",
            True,
            proxy,
            proxy,
            Mock(),
            login_only=True,
            existing_storage_state_json='{"cookies":[]}',
        )
        fake_session = {
            "url": "",
            "access_token": "tok-fresh",
            "session_json": '{"accessToken":"tok-fresh"}',
            "storage_state_json": '{"cookies":[]}',
            "pool_ready": True,
        }
        with patch("engines.protocol_login_core.login_account_via_protocol", return_value=dict(fake_session)) as mock_proto, \
             patch("engines.register_worker.sync_playwright", side_effect=AssertionError("Playwright must not be called!")):
            res = worker.run()
        mock_proto.assert_called_once()
        self.assertEqual(res["access_token"], "tok-fresh")

    def test_worker_login_session_snapshot_uses_protocol_login_without_trial_or_cookie_refresh(self):
        account = MailAccount(
            email="rebind@icloud.com",
            password="",
            client_id="",
            refresh_token="",
            raw="rebind@icloud.com",
            openai_password="Pass123!",
        )
        proxy = SimpleNamespace(chain_url="", dynamic_proxy="", local_proxy="http://127.0.0.1:7890")
        worker = OpenAIRegisterPayLinkWorker(
            account,
            "邮箱换绑登录确认",
            True,
            proxy,
            proxy,
            Mock(),
            login_only=True,
        )
        worker._check_session_trial_eligibility = Mock()
        fake_session = {
            "url": "",
            "access_token": "tok-rebind",
            "session_json": '{"accessToken":"tok-rebind"}',
            "storage_state_json": '{"cookies":[]}',
            "pool_ready": True,
        }
        with patch("engines.protocol_login_core.login_account_via_protocol", return_value=dict(fake_session)) as mock_proto, \
             patch("engines.register_worker.sync_playwright", side_effect=AssertionError("Playwright must not be called!")):
            res = worker.login_session_snapshot()
        self.assertEqual(res["access_token"], "tok-rebind")
        worker._check_session_trial_eligibility.assert_not_called()
        _, kwargs = mock_proto.call_args
        self.assertFalse(kwargs["allow_cookie_refresh"])

    def test_adapter_maps_deactivated_and_cancel_errors(self):
        account = MailAccount(
            email="dead@icloud.com",
            password="",
            client_id="",
            refresh_token="",
            raw="dead@icloud.com",
            openai_password="Pass123!",
        )
        with patch("engines.protocol_login_core.adapter.login_session", side_effect=ProtocolLoginError("account_deactivated: deleted")):
            with self.assertRaises(AccountFatalError):
                login_account_via_protocol(account, allow_cookie_refresh=False)

        stop = threading.Event()
        stop.set()
        with self.assertRaises(TaskCancelledError):
            login_account_via_protocol(account, stop_event=stop, allow_cookie_refresh=False)

    def test_paylink_refresh_falls_back_to_protocol_cookie_refresh_when_jwt_expired(self):
        expired_jwt = _fake_jwt(int(time.time()) - 7200)
        fresh_jwt = _fake_jwt(int(time.time()) + 86400)

        class FakeSession:
            headers = {"Authorization": "Bearer old"}

        class ExpiredResp:
            status_code = 200
            text = json.dumps({"accessToken": expired_jwt})

            def json(self):
                return {"accessToken": expired_jwt}

        with patch("adapters.chatgpt_http_transport.build_chatgpt_session", return_value=FakeSession()), \
             patch("adapters.chatgpt_http_transport.session_get_with_transport_fallback", return_value=ExpiredResp()):
            called = []

            def _fallback(_state, _proxy):
                called.append(True)
                return {
                    "access_token": fresh_jwt,
                    "session_json": json.dumps({"accessToken": fresh_jwt}),
                    "storage_state_json": '{"cookies":[{"name":"a","value":"b"}]}',
                }

            res = chatgpt_http_transport.refresh_access_token_from_storage_state(
                expired_jwt,
                '{"cookies":[{"name":"__Host-usc_x","value":"1","domain":"auth.openai.com"}]}',
                "http://127.0.0.1:7890",
                cookie_refresh_fallback=_fallback,
            )
        self.assertEqual(len(called), 1)
        self.assertEqual(res["access_token"], fresh_jwt)
        self.assertIn("storage_state_json", res)

    def test_passwordless_landing_on_email_verification_triggers_email_otp_send_before_reading(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 86400 * 7)
        events: list[str] = []

        def fake_otp_provider(_min_ts: float) -> str:
            events.append("read_otp")
            return "778899"

        def make_http(*_args, **_kwargs):
            def on_send(_sess, _url, _data, _kw):
                events.append("send_otp")
                return _FakeResponse(200, json_body={"continue_url": "https://auth.openai.com/email-verification"})

            def on_validate(_sess, _url, data, _kw):
                events.append("validate_otp")
                self.assertEqual(json.loads(data)["code"], "778899")
                return _FakeResponse(200, json_body={"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ok"})

            def on_callback(sess, _url, _data, _kw):
                sess.cookies.set("__Secure-next-auth.session-token", "new-sess", domain=".chatgpt.com")
                return _FakeResponse(302, headers={"location": "https://chatgpt.com/"})

            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                ("POST", "/api/auth/signin/openai", lambda s, u, d, k: _FakeResponse(200, json_body={"url": "https://auth.openai.com/oauth/authorize?client_id=test"})),
                ("GET", "/oauth/authorize", lambda s, u, d, k: _FakeResponse(200, text="email-verif", url="https://auth.openai.com/email-verification?auth_page=tok")),
                ("GET", "/api/accounts/email-otp/send", on_send),
                ("POST", "/api/accounts/email-otp/validate", on_validate),
                ("GET", "/api/auth/callback/openai", on_callback),
                ("GET", "https://chatgpt.com/api/auth/session", lambda s, u, d, k: _FakeResponse(
                    200,
                    json_body={"accessToken": fresh_jwt, "user": {"email": "nopw@icloud.com"}},
                )),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            return _FakeHttpSession(routes)

        res = login_session(
            "nopw@icloud.com",
            "",  # 无密码账号
            "",
            session_factory=make_http,
            email_otp_provider=fake_otp_provider,
            retry_count=0,
        )
        self.assertEqual(res["access_token"], fresh_jwt)
        self.assertEqual(events, ["send_otp", "read_otp", "validate_otp"])

    def test_email_otp_send_405_falls_back_to_post_and_429_fails_fast(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 86400 * 7)
        send_methods: list[str] = []

        def make_http_405(*_args, **_kwargs):
            def on_send_get(_sess, _url, _data, _kw):
                send_methods.append("GET")
                return _FakeResponse(405, json_body={"error": "method_not_allowed"})

            def on_send_post(_sess, _url, _data, _kw):
                send_methods.append("POST")
                return _FakeResponse(200, json_body={})

            def on_callback(sess, _url, _data, _kw):
                sess.cookies.set("__Secure-next-auth.session-token", "new-sess", domain=".chatgpt.com")
                return _FakeResponse(302, headers={"location": "https://chatgpt.com/"})

            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                ("POST", "/api/auth/signin/openai", lambda s, u, d, k: _FakeResponse(200, json_body={"url": "https://auth.openai.com/oauth/authorize?client_id=test"})),
                ("GET", "/oauth/authorize", lambda s, u, d, k: _FakeResponse(200, text="email-verif", url="https://auth.openai.com/email-verification")),
                ("GET", "/api/accounts/email-otp/send", on_send_get),
                ("POST", "/api/accounts/email-otp/send", on_send_post),
                ("POST", "/api/accounts/email-otp/validate", lambda s, u, d, k: _FakeResponse(200, json_body={"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ok"})),
                ("GET", "/api/auth/callback/openai", on_callback),
                ("GET", "https://chatgpt.com/api/auth/session", lambda s, u, d, k: _FakeResponse(200, json_body={"accessToken": fresh_jwt})),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            return _FakeHttpSession(routes)

        res = login_session(
            "nopw@icloud.com",
            "",
            "",
            session_factory=make_http_405,
            email_otp_provider=lambda _ts: "112233",
            retry_count=0,
        )
        self.assertEqual(res["access_token"], fresh_jwt)
        self.assertEqual(send_methods, ["GET", "POST"])

        def make_http_429(*_args, **_kwargs):
            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                ("POST", "/api/auth/signin/openai", lambda s, u, d, k: _FakeResponse(200, json_body={"url": "https://auth.openai.com/oauth/authorize?client_id=test"})),
                ("GET", "/oauth/authorize", lambda s, u, d, k: _FakeResponse(200, text="email-verif", url="https://auth.openai.com/email-verification")),
                ("GET", "/api/accounts/email-otp/send", lambda s, u, d, k: _FakeResponse(429, json_body={"error": {"code": "rate_limit"}})),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            return _FakeHttpSession(routes)

        otp_mock = Mock(side_effect=AssertionError("发码返回 429 时应立即失败，不应干等收件"))
        with self.assertRaisesRegex(ProtocolLoginError, "429"):
            login_session(
                "nopw@icloud.com",
                "",
                "",
                session_factory=make_http_429,
                email_otp_provider=otp_mock,
                retry_count=0,
            )
        otp_mock.assert_not_called()

    def test_email_otp_advances_min_timestamp_on_send_and_retries_once_on_wrong_code(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 86400 * 7)
        seen_min_ts: list[float] = []
        submitted_codes: list[str] = []
        codes = iter(["538616", "036580"])

        def make_http(*_args, **_kwargs):
            def on_validate(_sess, _url, data, _kw):
                code = json.loads(data).get("code")
                submitted_codes.append(code)
                if code == "538616":
                    return _FakeResponse(401, json_body={"error": {"code": "wrong_email_otp_code"}})
                return _FakeResponse(200, json_body={"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ok"})

            def on_callback(sess, _url, _data, _kw):
                sess.cookies.set("__Secure-next-auth.session-token", "new-sess", domain=".chatgpt.com")
                return _FakeResponse(302, headers={"location": "https://chatgpt.com/"})

            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                ("POST", "/api/auth/signin/openai", lambda s, u, d, k: _FakeResponse(200, json_body={"url": "https://auth.openai.com/oauth/authorize?client_id=test"})),
                ("GET", "/oauth/authorize", lambda s, u, d, k: _FakeResponse(200, text="email-verif", url="https://auth.openai.com/email-verification")),
                ("GET", "/api/accounts/email-otp/send", lambda s, u, d, k: _FakeResponse(200, json_body={})),
                ("POST", "/api/accounts/email-otp/validate", on_validate),
                ("GET", "/api/auth/callback/openai", on_callback),
                ("GET", "https://chatgpt.com/api/auth/session", lambda s, u, d, k: _FakeResponse(200, json_body={"accessToken": fresh_jwt})),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            return _FakeHttpSession(routes)

        before_call = time.time()

        def otp_provider(min_ts: float) -> str:
            seen_min_ts.append(min_ts)
            return next(codes)

        res = login_session(
            "rifling@icloud.com",
            "",
            "",
            session_factory=make_http,
            email_otp_provider=otp_provider,
            retry_count=0,
        )
        self.assertEqual(res["access_token"], fresh_jwt)
        self.assertEqual(submitted_codes, ["538616", "036580"])
        # min_timestamp must advance near send time (not stay 5s+ before authorize)
        self.assertGreaterEqual(seen_min_ts[0], before_call - 2.0)

    def test_totp_to_workspace_uses_mfa_verify_workspaces_without_legacy_cookie(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 86400 * 7)
        selected_ws: list[str] = []

        def make_http(*_args, **_kwargs):
            def on_ws_select(_sess, _url, data, _kw):
                selected_ws.append(json.loads(data).get("workspace_id", ""))
                return _FakeResponse(
                    200,
                    json_body={"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ok"},
                )

            def on_callback(sess, _url, _data, _kw):
                sess.cookies.set("__Secure-next-auth.session-token", "new-sess", domain=".chatgpt.com")
                return _FakeResponse(302, headers={"location": "https://chatgpt.com/"})

            routes = [
                ("GET", "/api/auth/csrf", lambda s, u, d, k: _FakeResponse(200, json_body={"csrfToken": "csrf-1"})),
                ("POST", "/api/auth/signin/openai", lambda s, u, d, k: _FakeResponse(200, json_body={"url": "https://auth.openai.com/oauth/authorize?client_id=test"})),
                ("GET", "/oauth/authorize", lambda s, u, d, k: _FakeResponse(200, text="email-verif", url="https://auth.openai.com/email-verification")),
                ("GET", "/log-in/password", lambda s, u, d, k: _FakeResponse(200, text="pw-page", url="https://auth.openai.com/log-in/password")),
                (
                    "POST",
                    "/api/accounts/password/verify",
                    lambda s, u, d, k: _FakeResponse(
                        200,
                        json_body={
                            "continue_url": "https://auth.openai.com/mfa-challenge/fac123?auth_page=p1",
                            "page": {"type": "mfa_challenge", "payload": {"factor_id": "fac123"}},
                        },
                    ),
                ),
                ("GET", "/mfa-challenge/fac123", lambda s, u, d, k: _FakeResponse(200, text="mfa", url="https://auth.openai.com/mfa-challenge/fac123")),
                ("POST", "/api/accounts/mfa/issue_challenge", lambda s, u, d, k: _FakeResponse(200, json_body={})),
                (
                    "POST",
                    "/api/accounts/mfa/verify",
                    lambda s, u, d, k: _FakeResponse(
                        200,
                        json_body={
                            "continue_url": "https://auth.openai.com/workspace?auth_page=p2",
                            "page": {
                                "type": "workspace",
                                "payload": {
                                    "workspaces": [
                                        {"id": "ws-team-1", "name": "MyTeam", "kind": "organization"},
                                        {"id": "ws-personal-1", "name": None, "kind": "personal"},
                                    ]
                                },
                            },
                        },
                    ),
                ),
                ("GET", "/workspace", lambda s, u, d, k: _FakeResponse(200, text="<html>savedPagePending</html>", url="https://auth.openai.com/workspace?auth_page=p2")),
                ("POST", "/api/accounts/workspace/select", on_ws_select),
                ("GET", "/api/auth/callback/openai", on_callback),
                ("GET", "https://chatgpt.com/api/auth/session", lambda s, u, d, k: _FakeResponse(200, json_body={"accessToken": fresh_jwt})),
                ("GET", "https://chatgpt.com/", lambda s, u, d, k: _FakeResponse(200, text="ok", url="https://chatgpt.com/")),
            ]
            return _FakeHttpSession(routes)

        res = login_session(
            "team-user@icloud.com",
            "SecretPass123!",
            "JBSWY3DPEHPK3PXP",
            session_factory=make_http,
            retry_count=0,
        )
        self.assertEqual(res["access_token"], fresh_jwt)
        self.assertEqual(selected_ws, ["ws-personal-1"])


if __name__ == "__main__":
    unittest.main()
