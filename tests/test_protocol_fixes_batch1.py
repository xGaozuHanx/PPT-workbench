"""Comprehensive unit tests for Batch 1 protocol/browser/paylink fixes."""
from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from adapters import account_liveness
from adapters import openai_auth
from adapters import token_checker
from core.app_models import MailAccount
from engines.protocol_login_core import adapter as plc_adapter
from engines.protocol_login_core import fingerprint_store, http_backend, protocol_login, protocol_mfa
from engines.register_worker import OpenAIRegisterPayLinkWorker
from workbench.protocol import device_auth, rt_auth, token_promo


def _make_fake_jwt(payload: dict) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{header}.{body}.sig"


class FingerprintStoreAndBackendTests(unittest.TestCase):
    def test_resolve_sticky_profile_dict_single_layer_json_and_legacy_double_encoded_read(self):
        with tempfile.TemporaryDirectory(prefix="fp-store-test-") as tmp:
            db_path = Path(tmp) / "fp.sqlite3"
            with (
                patch.object(fingerprint_store, "DB_STORE_PATH", db_path),
                patch.object(fingerprint_store, "STORE_PATH", Path(tmp) / "fp.json"),
                patch.object(fingerprint_store, "_DB_READY_PATH", ""),
            ):
                fingerprint_store.close_db_connections()
                try:
                    fp_dict, did = fingerprint_store.resolve_sticky_profile_dict(
                        "sticky-user@example.com", region="US", sticky=True
                    )
                    self.assertTrue(did)
                    self.assertIsInstance(fp_dict, dict)
                    self.assertTrue(fp_dict.get("ua"))
                    self.assertTrue(fp_dict.get("tls_impersonate"))

                    # Verify DB stores single-layer JSON object, NOT double-encoded JSON string.
                    ak = fingerprint_store._account_key(fingerprint_store.email_fingerprint_key("sticky-user@example.com"))
                    conn = sqlite3.connect(str(db_path))
                    try:
                        row = conn.execute(
                            "SELECT profile_json FROM account_fingerprints WHERE account_key = ?",
                            (ak,),
                        ).fetchone()
                    finally:
                        conn.close()
                    self.assertIsNotNone(row)
                    raw_profile = row[0]
                    decoded_once = json.loads(raw_profile)
                    self.assertIsInstance(decoded_once, dict)

                    # Inject legacy double-encoded profile_json row and verify read compatibility.
                    legacy_ak = fingerprint_store._account_key(
                        fingerprint_store.email_fingerprint_key("legacy-double@example.com")
                    )
                    double_encoded = json.dumps(raw_profile, ensure_ascii=False)
                    conn = sqlite3.connect(str(db_path))
                    try:
                        conn.execute(
                            "INSERT OR REPLACE INTO account_fingerprints "
                            "(account_key, device_id, fingerprint_id, profile_json, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (legacy_ak, did, "fp-legacy", double_encoded, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    fingerprint_store._MEM_CACHE.pop(legacy_ak, None)

                    fp_legacy, did_legacy = fingerprint_store.resolve_sticky_profile_dict(
                        "legacy-double@example.com", region="US", sticky=True
                    )
                    self.assertEqual(did_legacy, did)
                    self.assertIsInstance(fp_legacy, dict)
                    self.assertEqual(fp_legacy.get("ua"), fp_dict.get("ua"))
                finally:
                    fingerprint_store.close_db_connections()

    def test_fingerprint_store_concurrent_access_with_persistent_pool(self):
        with tempfile.TemporaryDirectory(prefix="fp-pool-test-") as tmp:
            db_path = Path(tmp) / "fp.sqlite3"
            with (
                patch.object(fingerprint_store, "DB_STORE_PATH", db_path),
                patch.object(fingerprint_store, "STORE_PATH", Path(tmp) / "fp.json"),
                patch.object(fingerprint_store, "_DB_READY_PATH", ""),
                patch.object(fingerprint_store, "_PERSISTENT_DB_POOL", True),
            ):
                fingerprint_store.close_db_connections()
                try:
                    def _worker(idx: int):
                        email = f"worker-{idx % 3}@example.com"
                        return fingerprint_store.resolve_sticky_profile_dict(email, region="US", sticky=True)

                    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                        results = list(pool.map(_worker, range(12)))
                    self.assertEqual(len(results), 12)
                    for fp_dict, did in results:
                        self.assertTrue(did)
                        self.assertIsInstance(fp_dict, dict)
                        self.assertTrue(fp_dict.get("ua"))
                finally:
                    fingerprint_store.close_db_connections()

    def test_wreq_session_patch_put_delete_delegate(self):
        sess = object.__new__(http_backend.WreqSession)
        sess.request = Mock(side_effect=lambda method, url, **kw: (method, url, kw))
        self.assertEqual(sess.patch("https://example.test/a", json={"x": 1}), ("PATCH", "https://example.test/a", {"json": {"x": 1}}))
        self.assertEqual(sess.put("https://example.test/b", data="hi"), ("PUT", "https://example.test/b", {"data": "hi"}))
        self.assertEqual(sess.delete("https://example.test/c", timeout=5), ("DELETE", "https://example.test/c", {"timeout": 5}))

    def test_adapter_and_protocol_mfa_use_resolve_sticky_profile_dict(self):
        fake_fp = ({"ua": "UA-Sticky", "sec_ch_ua": '"Chromium";v="145"'}, "did-sticky-1")
        acct = MailAccount("a@example.com", "", "", "", "", openai_password="pw")
        with (
            patch.object(plc_adapter, "resolve_sticky_profile_dict", return_value=fake_fp) as r1,
            patch.object(
                plc_adapter,
                "login_session",
                return_value={
                    "access_token": _make_fake_jwt({"exp": int(time.time()) + 3600}),
                    "session_json": "{}",
                    "storage_state_json": "{}",
                },
            ) as login_mock,
        ):
            plc_adapter.login_account_via_protocol(acct, proxy_url="http://p:8000", allow_cookie_refresh=False)
        r1.assert_called_once_with(email="a@example.com")
        self.assertEqual(login_mock.call_args.kwargs["fingerprint_profile"], fake_fp[0])
        self.assertEqual(login_mock.call_args.kwargs["device_id"], "did-sticky-1")

        acct2 = MailAccount("b@example.com", "", "", "", "", openai_password="pw")
        with patch.object(protocol_mfa, "resolve_sticky_profile_dict", return_value=fake_fp) as r2:
            with self.assertRaises(RuntimeError):
                protocol_mfa.enable_totp_mfa_via_protocol(
                    account=acct2,
                    access_token=_make_fake_jwt({"exp": int(time.time()) + 3600}),
                    storage_state_json="{}",
                    allow_protocol_relogin=False,
                    session_factory=Mock(side_effect=RuntimeError("stop-early")),
                )
        r2.assert_called_once_with(email="b@example.com")


class OpenAiAuthFixesTests(unittest.TestCase):
    def test_otp_validate_uses_30s_timeout(self):
        flow = object.__new__(openai_auth.OpenAIJsonAuthFlow)
        flow.account = MailAccount("otp@example.test", "", "", "", "")
        flow.log = Mock()
        flow.proxy_url = ""
        flow.email_otp_requested_at = time.time()
        flow._headers = lambda extra=None: dict(extra or {})
        fake_resp = Mock(ok=True, status_code=200)
        fake_resp.json.return_value = {"continue_url": "https://auth.openai.com/ok"}
        flow.session = Mock()
        flow.session.post.return_value = fake_resp

        fake_reader = Mock()
        fake_reader.wait_for_code.return_value = "123456"
        with patch.object(openai_auth, "HotmailOtpReader", return_value=fake_reader):
            cont = flow._email_otp_validate()
        self.assertEqual(cont, "https://auth.openai.com/ok")
        self.assertEqual(flow.session.post.call_args.kwargs["timeout"], 30)

    def test_normalize_openai_auth_record_redacts_raw_claims_and_tokens(self):
        secret_at = _make_fake_jwt({"secret_marker": "TOP_SECRET_CLAIM_VALUE"})
        secret_id = _make_fake_jwt({"other_claim": "ANOTHER_SECRET"})
        payload = {
            "access_token": secret_at,
            "id_token": secret_id,
            "refresh_token": "rt_SUPER_SECRET_RAW_VALUE",
        }
        with self.assertRaises(RuntimeError) as ctx:
            openai_auth.normalize_openai_auth_record("u@example.com", payload)
        msg = str(ctx.exception)
        self.assertIn("keys=", msg)
        self.assertNotIn("TOP_SECRET_CLAIM_VALUE", msg)
        self.assertNotIn("ANOTHER_SECRET", msg)
        self.assertNotIn("rt_SUPER_SECRET_RAW_VALUE", msg)
        self.assertNotIn(secret_at, msg)

        with self.assertRaises(RuntimeError) as ctx2:
            openai_auth.normalize_openai_auth_record("u@example.com", {"refresh_token": "rt_SECRET_2"})
        msg2 = str(ctx2.exception)
        self.assertIn("keys=", msg2)
        self.assertNotIn("rt_SECRET_2", msg2)


class ProtocolStateMachineFixesTests(unittest.TestCase):
    def test_complete_totp_challenge_retries_next_30s_step_and_honors_stop_event(self):
        http = Mock()
        mfa_page_resp = Mock(status_code=200, text="<html></html>", headers={})
        http.get.return_value = mfa_page_resp
        issue_resp = Mock(status_code=200, text="{}", headers={})
        issue_resp.json.return_value = {}
        fail_resp = Mock(status_code=400, text='{"error":{"code":"invalid_code"}}', headers={})
        fail_resp.json.return_value = {"error": {"code": "invalid_code"}}
        ok_resp = Mock(status_code=200, text='{"continue_url":"https://chatgpt.com/","page":{"type":"done"}}', headers={})
        ok_resp.json.return_value = {"continue_url": "https://chatgpt.com/", "page": {"type": "done"}}
        http.post.side_effect = [issue_resp, fail_resp, ok_resp]

        sleeps: list[float] = []

        def _fake_sleep(secs, cancel_requested=None, stop_event=None):
            sleeps.append(secs)

        with (
            patch.object(protocol_login, "totp_code", side_effect=["111222", "333444"]),
            patch.object(protocol_login, "_sleep_cancellable", side_effect=_fake_sleep),
            patch.object(protocol_login.time, "time", side_effect=[3010.0, 3011.0, 3035.0]),
        ):
            _kind, cont = protocol_login._complete_totp_challenge(
                "UA",
                http,
                "factor-1",
                "JBSWY3DPEHPK3PXP",
                "https://auth.openai.com/mfa-challenge/factor-1",
            )
        self.assertEqual(cont, "https://chatgpt.com/")
        # 1 issue_challenge + 2 verify attempts
        self.assertEqual(http.post.call_count, 3)
        self.assertGreaterEqual(len(sleeps), 1)

        # Honors stop_event immediately during cancellable wait
        stop_ev = threading.Event()
        stop_ev.set()
        with self.assertRaises(protocol_login.ProtocolLoginCancelled):
            protocol_login._sleep_cancellable(5.0, stop_event=stop_ev)

    def test_complete_email_otp_challenge_posts_resend_and_advances_min_timestamp(self):
        http = Mock()
        wrong_resp = Mock(status_code=401, text='{"error":{"code":"wrong_email_otp_code"}}', headers={})
        wrong_resp.json.return_value = {"error": {"code": "wrong_email_otp_code"}}
        send_resp = Mock(status_code=200, text='{"ok":true}', headers={})
        send_resp.json.return_value = {"ok": True}
        ok_resp = Mock(status_code=200, text='{"continue_url":"https://chatgpt.com/after-otp","page":{"type":"done"}}', headers={})
        ok_resp.json.return_value = {"continue_url": "https://chatgpt.com/after-otp", "page": {"type": "done"}}
        http.post.side_effect = [wrong_resp, send_resp, ok_resp]

        seen_timestamps: list[float] = []

        def _otp_provider(min_ts: float) -> str:
            seen_timestamps.append(min_ts)
            return "111111" if len(seen_timestamps) == 1 else "222222"

        _kind, cont, _data = protocol_login._complete_email_otp_challenge(
            "UA",
            http,
            _otp_provider,
            "https://auth.openai.com/email-verification",
            min_timestamp=1000.0,
        )
        self.assertEqual(cont, "https://chatgpt.com/after-otp")
        self.assertEqual(len(seen_timestamps), 2)
        self.assertGreater(seen_timestamps[1], seen_timestamps[0])
        post_urls = [c.args[0] for c in http.post.call_args_list]
        self.assertIn(f"{protocol_login.AUTH}/api/accounts/email-otp/send", post_urls)

    def test_rt_auth_extract_callback_code_rejects_missing_state(self):
        code1, err1 = rt_auth._extract_callback_code("http://localhost:1455/auth/callback?code=abc123", "expected-state")
        self.assertEqual(code1, "")
        self.assertIn("state", err1)

        code2, err2 = rt_auth._extract_callback_code("http://localhost:1455/auth/callback?code=abc123&state=wrong", "expected-state")
        self.assertEqual(code2, "")
        self.assertIn("state", err2)

        code3, err3 = rt_auth._extract_callback_code(
            "http://localhost:1455/auth/callback?code=abc123&state=expected-state",
            "expected-state",
        )
        self.assertEqual((code3, err3), ("abc123", ""))

    def test_walk_to_chatgpt_relays_email_otp_after_2fa(self):
        http = Mock()
        http.cookies = {}
        otp_called: list[bool] = []

        def _fake_totp(*_args, **_kwargs):
            return ("email_otp_verification", "https://auth.openai.com/email-verification")

        def _fake_email_otp(*_args, **_kwargs):
            otp_called.append(True)
            return ("done", "https://chatgpt.com/", {"ok": True})

        mfa_resp = Mock(
            status_code=200,
            url="https://auth.openai.com/mfa-challenge/f-1",
            headers={},
            text='{"page":{"type":"mfa_challenge"},"data":{"factors":[{"id":"f-1","type":"totp"}]}}',
        )
        mfa_resp.json.return_value = {"page": {"type": "mfa_challenge"}, "data": {"factors": [{"id": "f-1", "type": "totp"}]}}
        final_resp = Mock(status_code=200, url="https://chatgpt.com/", headers={}, text="<html>ok</html>")
        http.get.side_effect = [mfa_resp, final_resp]

        with (
            patch.object(protocol_login, "_complete_totp_challenge", side_effect=_fake_totp),
            patch.object(protocol_login, "_complete_email_otp_challenge", side_effect=_fake_email_otp),
        ):
            res = protocol_login._walk_to_chatgpt(
                "UA",
                http,
                "did-1",
                "https://auth.openai.com/mfa-challenge/f-1",
                lambda _m: None,
                totp_secret="JBSWY3DPEHPK3PXP",
                email_otp_provider=lambda _ts: "654321",
            )
        self.assertEqual(otp_called, [True])
        self.assertEqual(res["last_url"], "https://chatgpt.com/")
        self.assertTrue(res["mfa_resolved"])


class TokenCheckerLivenessPromoTests(unittest.TestCase):
    def test_me_headers_no_malformed_ua_and_session_closed_and_transport_raise(self):
        self.assertNotIn("User-Agent", token_checker.ME_HEADERS)

        fake_sess = Mock()
        fake_sess.headers = {}
        fake_sess.proxies = {}
        fake_sess.cookies = {}
        fake_sess.trust_env = False

        def _failing_get(_sess, _url, **_kw):
            raise ConnectionError("proxy reset")

        with self.assertRaises(ConnectionError):
            token_checker.check_me_token(
                "at-1",
                session_factory=lambda *_a, **_kw: fake_sess,
                session_get=_failing_get,
                raise_on_transport_error=True,
            )
        fake_sess.close.assert_called_once()

        fake_sess2 = Mock()
        res = token_checker.check_v4_campaigns(
            "at-1",
            session_factory=lambda *_a, **_kw: fake_sess2,
            session_get=_failing_get,
            raise_on_transport_error=False,
        )
        self.assertNotEqual(res["status"], "ok")
        self.assertTrue(res["error"])
        fake_sess2.close.assert_called_once()

    def test_account_liveness_skips_session_refresh_when_jwt_fresh(self):
        fresh_at = _make_fake_jwt({"exp": int(time.time()) + 7200, "sub": "user-1"})
        refresh_mock = Mock(return_value="refreshed-at")
        fake_sess = Mock()
        ok_resp = Mock(status_code=200, text='{"accounts":{"default":{"account":{"plan_type":"free"}}}}')
        ok_resp.json.return_value = {"accounts": {"default": {"account": {"plan_type": "free"}}}}

        res = account_liveness.check_account_liveness(
            fresh_at,
            storage_state_json='{"cookies":[{"name":"__Secure-next-auth.session-token","value":"tok"}]}',
            refresh_access_token_fn=refresh_mock,
            session_factory=lambda *_a, **_kw: fake_sess,
            session_get=lambda _s, _u, **_kw: ok_resp,
        )
        self.assertEqual(res["status"], "alive")
        refresh_mock.assert_not_called()
        fake_sess.close.assert_called_once()

    def test_token_promo_reuses_single_session_and_propagates_transport_error(self):
        shared_sess = Mock()
        acct = MailAccount("promo@example.com", "", "", "", "")
        session_payload = {"access_token": "at-1", "storage_state_json": "{}"}
        with (
            patch.object(token_promo, "build_token_check_session", return_value=shared_sess) as build_sess,
            patch.object(
                token_promo,
                "check_account_liveness",
                return_value={"status": "alive", "http_status": 200, "reason": "", "access_token": "at-1"},
            ) as liveness_mock,
            patch.object(
                token_promo,
                "check_v4_campaigns",
                return_value={"ok": True, "status_code": 200, "has_team_promo": True, "has_plus_promo": False, "promo_codes": ["team-free"]},
            ) as v4_mock,
            patch.object(
                token_promo,
                "check_me_token",
                return_value={"ok": True, "status_code": 200, "subscription_status": "free"},
            ) as me_mock,
        ):
            out = token_promo.check_liveness_for_account(acct, session_payload, proxy_url="http://p:8000")

        self.assertEqual(out["status"], "alive")
        build_sess.assert_called_once()
        self.assertIs(liveness_mock.call_args.kwargs["session"], shared_sess)
        self.assertTrue(liveness_mock.call_args.kwargs["raise_on_transport_error"])
        self.assertIs(v4_mock.call_args.kwargs["session"], shared_sess)
        self.assertTrue(v4_mock.call_args.kwargs["raise_on_transport_error"])
        self.assertIs(me_mock.call_args.kwargs["session"], shared_sess)
        self.assertTrue(me_mock.call_args.kwargs["raise_on_transport_error"])
        shared_sess.close.assert_called_once()


class BrowserFallbackFixesTests(unittest.TestCase):
    def _bare_worker(self) -> OpenAIRegisterPayLinkWorker:
        w = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        w.account = MailAccount("browser@example.test", "", "", "", "")
        w.stop_event = threading.Event()
        w.log = Mock()
        w._device_auth_flow = False
        return w

    def test_decode_totp_qr_image_warns_when_all_decoders_missing(self):
        w = self._bare_worker()
        real_import = __import__

        def _block_qr_libs(name, *args, **kwargs):
            if name in ("zxingcpp", "cv2", "pyzbar") or name.startswith("pyzbar."):
                raise ImportError(f"blocked {name}")
            return real_import(name, *args, **kwargs)

        with (
            patch("builtins.__import__", side_effect=_block_qr_libs),
            self.assertLogs("register_worker_pkg.security_browser", level="WARNING") as logs,
        ):
            result = w._decode_totp_qr_image(b"not-a-real-png")
        self.assertEqual(result, "")
        self.assertTrue(any("zxingcpp" in line for line in logs.output))
        w.log.assert_called()

    def test_decode_auth_session_workspace_prefers_parts0_and_falls_back_to_parts1(self):
        w = self._bare_worker()
        p0 = base64.urlsafe_b64encode(json.dumps({"workspaces": [{"id": "ws-part0"}]}).encode()).decode().rstrip("=")
        p1 = base64.urlsafe_b64encode(json.dumps({"workspaces": [{"id": "ws-part1"}]}).encode()).decode().rstrip("=")

        page0 = Mock()
        page0.context.cookies.return_value = [{"name": "oai-client-auth-session", "value": f"{p0}.sig"}]
        self.assertEqual(w._decode_auth_session_workspace(page0), "ws-part0")
        page0.context.cookies.assert_called_once_with(["https://chatgpt.com", "https://auth.openai.com"])

        page1 = Mock()
        page1.context.cookies.return_value = [{"name": "oai-client-auth-session", "value": f"notjson.{p1}.sig"}]
        self.assertEqual(w._decode_auth_session_workspace(page1), "ws-part1")

    def test_submit_email_code_completes_on_deviceauth_and_no_forced_chatgpt_goto(self):
        w = self._bare_worker()
        w._device_auth_flow = True
        w.otp_reader = Mock()
        w.otp_reader.wait_for_code.return_value = "123456"
        w._wait = Mock()
        w._has_chatgpt_session = Mock(return_value=False)
        w._validate_email_code_api = Mock()
        w._visible_inputs = Mock(return_value=[Mock()])
        w._fill_first_visible = Mock(return_value=True)
        w._click_continue = Mock()

        def _step_clock(step: float):
            t = [100.0]

            def _now():
                t[0] += step
                return t[0]

            return _now

        # Case 1: lands on /deviceauth/ -> returns True without goto(chatgpt.com)
        page1 = Mock()
        page1.is_closed.return_value = False
        page1.inner_text.return_value = "Enter code"
        page1.url = "https://auth.openai.com/deviceauth/callback"
        with patch("engines.register_worker_pkg.login_and_session.time.time", side_effect=_step_clock(1.0)):
            result1 = w._submit_email_code(page1, 0.0)
        self.assertTrue(result1)
        page1.goto.assert_not_called()

        # Case 2: timeout while in device-auth flow -> must NOT force page.goto("https://chatgpt.com/")
        page2 = Mock()
        page2.is_closed.return_value = False
        page2.inner_text.return_value = "Enter code"
        page2.url = "https://auth.openai.com/email-verification"
        with patch("engines.register_worker_pkg.login_and_session.time.time", side_effect=_step_clock(20.0)):
            w._submit_email_code(page2, 0.0)
        page2.goto.assert_not_called()

    def test_handle_add_phone_via_api_sends_phone_before_waiting_code(self):
        w = self._bare_worker()
        call_order: list[str] = []

        class _FakeProvider:
            def next(self):
                return SimpleNamespace(number="+15551234567")

            def wait_for_code(self, _act):
                call_order.append("wait_for_code")
                return "654321"

        w.phone_provider = _FakeProvider()

        def _fake_auth_api(_page, url, method="POST", body=None, **_kw):
            call_order.append(f"{method}:{url}")
            if url.endswith("/send"):
                self.assertEqual(body, {"phone_number": "+15551234567", "channel": "sms"})
                return {"ok": True, "data": {}}
            self.assertEqual(body, {"code": "654321"})
            return {"ok": True, "data": {"continue_url": ""}}

        w._auth_api = _fake_auth_api
        w._goto_continue = Mock()
        ok = w._handle_add_phone_via_api(Mock())
        self.assertTrue(ok)
        self.assertEqual(
            call_order,
            [
                "POST:https://auth.openai.com/api/accounts/add-phone/send",
                "wait_for_code",
                "POST:https://auth.openai.com/api/accounts/phone-otp/validate",
            ],
        )


if __name__ == "__main__":
    unittest.main()
