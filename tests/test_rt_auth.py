"""Unit tests for pure-HTTP PKCE Refresh Token (RT) acquisition and hybrid fallback."""
from __future__ import annotations

import base64
import json
import tempfile
import time
import unittest
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from core.app_models import MailAccount
from workbench.protocol.rt_auth import (
    RtAuthNeedsBrowserError,
    RtRefreshError,
    authorize_rt_via_protocol,
    refresh_access_token_via_rt,
)
from workbench.api import WorkbenchRuntime


def _make_fake_jwt(exp: int, *, email: str = "u@icloud.com", plan_type: str = "plus") -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    payload = {
        "exp": exp,
        "iat": exp - 3600,
        "https://api.openai.com/profile": {"email": email},
        "https://api.openai.com/auth": {"chatgpt_plan_type": plan_type},
    }
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class _FakeJar:
    def __init__(self) -> None:
        self.jar = CookieJar()

    def set(self, name: str, value: str, domain: str = ".auth.openai.com", path: str = "/") -> None:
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


class _FakeResp:
    def __init__(self, status_code: int = 200, *, json_body=None, text: str = "", headers=None, url: str = "") -> None:
        self.status_code = status_code
        self._json_body = json_body
        self.text = json.dumps(json_body) if json_body is not None else text
        self.headers = dict(headers or {})
        self.url = url

    def json(self):
        if self._json_body is not None:
            return self._json_body
        return json.loads(self.text)


class _FakeHttp:
    def __init__(self, routes) -> None:
        self.headers = {"user-agent": "Mozilla/5.0 Chrome/146.0.0.0"}
        self.cookies = _FakeJar()
        self._routes = routes
        self.calls = []
        self.closed = False

    def _dispatch(self, method: str, url: str, data=None, **kwargs):
        self.calls.append((method, url, data))
        for m, pat, fn in self._routes:
            if m == method and pat in url:
                return fn(self, url, data, kwargs)
        raise AssertionError(f"Unexpected HTTP call: {method} {url}")

    def get(self, url: str, **kwargs):
        return self._dispatch("GET", url, None, **kwargs)

    def post(self, url: str, data=None, **kwargs):
        return self._dispatch("POST", url, data, **kwargs)

    def close(self) -> None:
        self.closed = True


def _v2_storage_state() -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"ES256"}').decode().rstrip("=")
    usc_body = base64.urlsafe_b64encode(
        json.dumps({"encrypted_authenticated_data": "us_v2_rt_test_001"}).encode()
    ).decode().rstrip("=")
    man_body = base64.urlsafe_b64encode(json.dumps({"names": ["usc_rt01"]}).encode()).decode().rstrip("=")
    return json.dumps(
        {
            "cookies": [
                {"name": "usc_rt01", "value": f"{hdr}.{usc_body}.sig", "domain": ".auth.openai.com", "path": "/"},
                {"name": "unified_session_manifest", "value": f"{hdr}.{man_body}.sig", "domain": ".auth.openai.com", "path": "/"},
            ]
        }
    )


class ProtocolRtAuthTests(unittest.TestCase):
    def test_pure_http_pkce_flow_obtains_rt_with_v2_cookies(self):
        captured_state = {"state": ""}

        def make_http(*_args, **_kwargs):
            def on_authorize(_s, url, _d, _k):
                qs = parse_qs(urlparse(url).query)
                captured_state["state"] = qs["state"][0]
                self.assertEqual(qs["scope"][0], "openid email profile offline_access")
                self.assertNotIn("prompt", qs)
                return _FakeResp(302, headers={"Location": "https://auth.openai.com/choose-an-account?auth_page=1"})

            def on_select_account(_s, _u, data, _k):
                self.assertEqual(json.loads(data)["session_id"], "us_v2_rt_test_001")
                return _FakeResp(
                    200,
                    json_body={
                        "continue_url": "https://auth.openai.com/sign-in-with-chatgpt/codex/consent",
                        "page": {
                            "payload": {
                                "workspaces": [
                                    {"id": "ws_personal_1", "kind": "personal", "name": "Personal"},
                                    {"id": "ws_team_9", "kind": "organization", "name": "Acme Team"},
                                ]
                            }
                        },
                    },
                )

            def on_select_workspace(_s, _u, data, _k):
                # Prefers organization/Team workspace over personal when present
                self.assertEqual(json.loads(data)["workspace_id"], "ws_team_9")
                cb = f"http://localhost:1455/auth/callback?code=ac_test_999&state={captured_state['state']}"
                return _FakeResp(200, json_body={"continue_url": cb})

            def on_token(_s, _u, data, _k):
                qs = parse_qs(str(data or ""))
                self.assertEqual(qs["grant_type"][0], "authorization_code")
                self.assertEqual(qs["code"][0], "ac_test_999")
                self.assertTrue(qs["code_verifier"][0])
                return _FakeResp(
                    200,
                    json_body={
                        "refresh_token": "rt_live_secret_token_xyz",
                        "access_token": "at_oauth_123",
                        "id_token": "id_tok_123",
                        "expires_in": 864000,
                    },
                )

            return _FakeHttp(
                [
                    ("GET", "/oauth/authorize", on_authorize),
                    ("GET", "/choose-an-account", lambda s, u, d, k: _FakeResp(200, text="<html>choose</html>", url=u)),
                    ("POST", "/api/accounts/session/select", on_select_account),
                    ("GET", "/sign-in-with-chatgpt/codex/consent", lambda s, u, d, k: _FakeResp(200, text="<html>consent</html>", url=u)),
                    ("POST", "/api/accounts/workspace/select", on_select_workspace),
                    ("POST", "/oauth/token", on_token),
                ]
            )

        acct = MailAccount("team@icloud.com", "", "", "", "")
        res = authorize_rt_via_protocol(
            acct,
            {"storage_state_json": _v2_storage_state()},
            session_factory=make_http,
        )
        self.assertEqual(res["mode"], "protocol")
        self.assertEqual(res["refresh_token"], "rt_live_secret_token_xyz")
        self.assertEqual(res["workspace_id"], "ws_team_9")
        self.assertEqual(res["workspace_name"], "Acme Team")

    def test_expired_session_triggers_protocol_relogin_then_obtains_rt(self):
        attempts = {"n": 0}
        captured_state = {"state": ""}

        def make_http(*_args, **_kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                return _FakeHttp(
                    [
                        ("GET", "/oauth/authorize", lambda s, u, d, k: _FakeResp(302, headers={"Location": "https://auth.openai.com/log-in"})),
                        ("GET", "/log-in", lambda s, u, d, k: _FakeResp(200, text="<html>login</html>", url=u)),
                    ]
                )

            def on_auth(_s, url, _d, _k):
                captured_state["state"] = parse_qs(urlparse(url).query)["state"][0]
                cb = f"http://localhost:1455/auth/callback?code=ac_relogged&state={captured_state['state']}"
                return _FakeResp(302, headers={"Location": cb})

            return _FakeHttp(
                [
                    ("GET", "/oauth/authorize", on_auth),
                    ("POST", "/oauth/token", lambda s, u, d, k: _FakeResp(200, json_body={"refresh_token": "rt_after_relogin"})),
                ]
            )

        acct = MailAccount("u@icloud.com", "", "", "", "")
        with patch(
            "workbench.protocol.rt_auth.login_account_via_protocol",
            return_value={"access_token": "fresh_at", "storage_state_json": _v2_storage_state()},
        ) as mock_relogin:
            res = authorize_rt_via_protocol(
                acct,
                {"storage_state_json": _v2_storage_state()},
                session_factory=make_http,
            )
        mock_relogin.assert_called_once()
        self.assertEqual(res["refresh_token"], "rt_after_relogin")

    def test_engine_rt_auth_preserves_account_type_and_falls_back_to_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = WorkbenchRuntime(db_path=Path(tmp) / "wb.db", auto_migrate_legacy=False)
            try:
                rt.accounts.upsert_account(
                    MailAccount("free@icloud.com", "", "", "", "", account_type="free")
                )
                rt.accounts.upsert_session("free@icloud.com", {"storage_state_json": _v2_storage_state()})

                with patch(
                    "workbench.jobs.engine.authorize_rt_via_protocol",
                    side_effect=RtAuthNeedsBrowserError("cf challenge"),
                ), patch(
                    "workbench.jobs.engine.run_browser_rt_authorization",
                    return_value={"refresh_token": "rt_from_browser_fb"},
                ) as mock_browser:
                    task = rt.engine.submit_task("rt_auth", ["free@icloud.com"], config={"concurrency": 1})
                    self.assertTrue(rt.engine.wait_for_task_completion(task["task_id"], timeout=10.0))

                mock_browser.assert_called_once()
                saved = rt.accounts.get_account("free@icloud.com")
                self.assertIsNotNone(saved)
                self.assertEqual(saved.openai_rt, "rt_from_browser_fb")
                # Must NOT clobber free -> plus!
                self.assertEqual(saved.account_type, "free")
            finally:
                rt.close()

    def test_refresh_access_token_via_rt_rotates_and_handles_invalid_grant(self):
        def make_http_ok(*_args, **_kwargs):
            def on_token(_s, _u, data, _k):
                form = parse_qs(str(data or ""))
                self.assertEqual(form["grant_type"][0], "refresh_token")
                self.assertEqual(form["refresh_token"][0], "rt_old_111")
                return _FakeResp(
                    200,
                    json_body={
                        "access_token": "at_fresh_222",
                        "refresh_token": "rt_rotated_333",
                        "expires_in": 864000,
                    },
                )

            return _FakeHttp([("POST", "/oauth/token", on_token)])

        res = refresh_access_token_via_rt("rt_old_111", email="u@icloud.com", session_factory=make_http_ok)
        self.assertEqual(res["access_token"], "at_fresh_222")
        self.assertEqual(res["refresh_token"], "rt_rotated_333")
        self.assertTrue(res["rt_rotated"])

        def make_http_invalid(*_args, **_kwargs):
            return _FakeHttp(
                [("POST", "/oauth/token", lambda s, u, d, k: _FakeResp(401, json_body={"error": "invalid_grant"}))]
            )

        with self.assertRaises(RtRefreshError) as ctx:
            refresh_access_token_via_rt("rt_dead_999", email="u@icloud.com", session_factory=make_http_invalid)
        self.assertTrue(ctx.exception.invalid_grant)

    def test_engine_rt_refresh_and_promo_auto_refresh_respect_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = WorkbenchRuntime(db_path=Path(tmp) / "wb.db", auto_migrate_legacy=False)
            try:
                future_at = _make_fake_jwt(int(time.time()) + 7200, email="plus@icloud.com", plan_type="plus")
                expired_at = _make_fake_jwt(int(time.time()) - 3600, email="plus@icloud.com", plan_type="plus")
                ss_json = _v2_storage_state()

                rt.accounts.upsert_account(
                    MailAccount("plus@icloud.com", "", "", "", "", account_type="plus", openai_rt="rt_v1")
                )
                rt.accounts.upsert_session(
                    "plus@icloud.com",
                    {"access_token": expired_at, "storage_state_json": ss_json},
                )

                # 1. Standalone rt_refresh updates AT & rotates RT while preserving storage_state_json
                with patch(
                    "workbench.jobs.engine.refresh_access_token_via_rt",
                    return_value={
                        "access_token": future_at,
                        "refresh_token": "rt_v2",
                        "openai_rt": "rt_v2",
                        "rt_rotated": True,
                        "expires_in": 7200,
                    },
                ) as mock_rt_ref:
                    t1 = rt.engine.submit_task("rt_refresh", ["plus@icloud.com"], config={"concurrency": 1})
                    self.assertTrue(rt.engine.wait_for_task_completion(t1["task_id"], timeout=5.0))
                mock_rt_ref.assert_called_once()

                acct_after = rt.accounts.get_account("plus@icloud.com")
                sess_after = rt.accounts.get_session("plus@icloud.com")
                self.assertEqual(acct_after.openai_rt, "rt_v2")
                self.assertEqual(sess_after["access_token"], future_at)
                self.assertEqual(sess_after["storage_state_json"], ss_json)

                # 2. only_if_expired=True skips when AT is still valid
                with patch("workbench.jobs.engine.refresh_access_token_via_rt") as mock_skip:
                    t2 = rt.engine.submit_task(
                        "rt_refresh",
                        ["plus@icloud.com"],
                        config={"concurrency": 1, "only_if_expired": True},
                    )
                    self.assertTrue(rt.engine.wait_for_task_completion(t2["task_id"], timeout=5.0))
                mock_skip.assert_not_called()

                # 3. Expire AT again: promo_check with auto_refresh_at_with_rt=True refreshes via RT (no full login!)
                rt.accounts.upsert_session("plus@icloud.com", {"access_token": expired_at}, merge=True)
                rt.settings.set_many({"auto_refresh_at_with_rt": True})
                with (
                    patch(
                        "workbench.protocol.token_promo.refresh_access_token_via_rt",
                        return_value={
                            "access_token": future_at,
                            "refresh_token": "rt_v3",
                            "openai_rt": "rt_v3",
                            "rt_rotated": True,
                            "expires_in": 7200,
                        },
                    ) as mock_auto_rt,
                    patch("workbench.protocol.token_promo.login_account_via_protocol") as mock_login,
                    patch(
                        "workbench.protocol.token_promo.check_me_token",
                        return_value={"status": "available", "phone_number": "+5511951698013"},
                    ),
                    patch(
                        "workbench.protocol.token_promo.check_promo_token",
                        return_value={"status": "not_eligible", "eligible": False},
                    ),
                    patch(
                        "workbench.protocol.token_promo.check_v4_campaigns",
                        return_value={"status": "ok", "campaigns": [], "plan_types": ["plus"], "detected_account_type": "plus"},
                    ),
                ):
                    t3 = rt.engine.submit_task("promo_check", ["plus@icloud.com"], config={"concurrency": 1})
                    self.assertTrue(rt.engine.wait_for_task_completion(t3["task_id"], timeout=5.0))

                mock_auto_rt.assert_called_once()
                mock_login.assert_not_called()
                self.assertEqual(rt.accounts.get_account("plus@icloud.com").openai_rt, "rt_v3")
                self.assertEqual(rt.accounts.get_session("plus@icloud.com")["access_token"], future_at)

                # 4. With auto_refresh_at_with_rt=False, promo_check does NOT touch RT!
                rt.accounts.upsert_session("plus@icloud.com", {"access_token": expired_at}, merge=True)
                rt.settings.set_many({"auto_refresh_at_with_rt": False})
                with (
                    patch("workbench.protocol.token_promo.refresh_access_token_via_rt") as mock_rt_off,
                    patch(
                        "workbench.protocol.token_promo.login_account_via_protocol",
                        return_value={"access_token": future_at, "storage_state_json": ss_json},
                    ) as mock_login_on,
                    patch(
                        "workbench.protocol.token_promo.check_me_token",
                        return_value={"status": "available", "phone_number": ""},
                    ),
                    patch(
                        "workbench.protocol.token_promo.check_promo_token",
                        return_value={"status": "not_eligible", "eligible": False},
                    ),
                    patch(
                        "workbench.protocol.token_promo.check_v4_campaigns",
                        return_value={"status": "ok", "campaigns": [], "plan_types": ["plus"], "detected_account_type": "plus"},
                    ),
                ):
                    t4 = rt.engine.submit_task("promo_check", ["plus@icloud.com"], config={"concurrency": 1})
                    self.assertTrue(rt.engine.wait_for_task_completion(t4["task_id"], timeout=5.0))

                mock_rt_off.assert_not_called()
                mock_login_on.assert_called_once()
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
