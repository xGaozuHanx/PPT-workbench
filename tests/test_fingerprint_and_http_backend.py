"""Unit tests for protocol_login_core.fingerprint_store and protocol_login_core.http_backend."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from engines.protocol_login_core import fingerprint_store as fp_store
from engines.protocol_login_core import http_backend
from engines.protocol_login_core.register_profile import profile_from_json, profile_to_json, random_profile


class FingerprintStoreUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._orig_db_path = fp_store.DB_STORE_PATH
        self._orig_store_path = fp_store.STORE_PATH
        fp_store.close_db_connections()
        fp_store.DB_STORE_PATH = self.root / "test_fingerprints.db"
        fp_store.STORE_PATH = self.root / "test_fingerprints.json"
        fp_store.reset_fingerprint_cache()

    def tearDown(self) -> None:
        fp_store.close_db_connections()
        fp_store.DB_STORE_PATH = self._orig_db_path
        fp_store.STORE_PATH = self._orig_store_path
        fp_store.reset_fingerprint_cache()
        self._tmp.cleanup()

    def test_decode_and_encode_profile_json_single_and_double_layer(self):
        obj = {"browser": "chrome", "region": "US", "major": 146}
        single = json.dumps(obj, separators=(",", ":"), sort_keys=True)
        double = json.dumps(single)
        triple = json.dumps(double)

        d1, c1 = fp_store._decode_profile_json(single)
        d2, c2 = fp_store._decode_profile_json(double)
        d3, c3 = fp_store._decode_profile_json(triple)
        d4, c4 = fp_store._decode_profile_json(single.encode("utf-8"))
        d5, c5 = fp_store._decode_profile_json(obj)

        self.assertEqual(d1, obj)
        self.assertEqual(d2, obj)
        self.assertEqual(d3, obj)
        self.assertEqual(d4, obj)
        self.assertEqual(d5, obj)
        self.assertEqual({c1, c2, c3, c4, c5}, {single})

        self.assertEqual(fp_store._encode_profile_json(double), single)
        self.assertEqual(fp_store._encode_profile_json(obj), single)
        self.assertEqual(fp_store._encode_profile_json(None), "{}")

        # Invalid or non-dict inputs return (None, "")
        self.assertEqual(fp_store._decode_profile_json(""), (None, ""))
        self.assertEqual(fp_store._decode_profile_json("not-json"), (None, ""))
        self.assertEqual(fp_store._decode_profile_json("[1,2,3]"), (None, ""))

    def test_sticky_fingerprint_persistence_and_batch_guards(self):
        self.assertEqual(fp_store.get_account_fingerprints([]), [])
        with self.assertRaises(ValueError):
            fp_store.get_account_fingerprints([{"account_id": f"a{i}"} for i in range(501)])
        with self.assertRaises(ValueError):
            fp_store.get_account_fingerprint("")

        prof1, did1 = fp_store.get_account_fingerprint("acct_sticky_1", region="JP")
        self.assertEqual(prof1.region, "JP")

        # Clear memory cache so next lookup must read from SQLite
        fp_store.reset_fingerprint_cache()
        prof2, did2 = fp_store.get_account_fingerprint("acct_sticky_1", region="JP")
        self.assertEqual(did1, did2)
        self.assertEqual(profile_to_json(prof1), profile_to_json(prof2))
        self.assertTrue(fp_store.audit_fingerprint(prof2, did2)["ok"])

    def test_resolve_sticky_fingerprint_bridges_email_to_account_id_and_supports_ephemeral(self):
        # Ephemeral mode does not persist to SQLite
        ep_prof, ep_did = fp_store.resolve_sticky_fingerprint(email="ephemeral@test.com", region="DE", sticky=False)
        self.assertEqual(ep_prof.region, "DE")
        self.assertTrue(ep_did)
        self.assertFalse(fp_store.DB_STORE_PATH.exists())

        with self.assertRaises(ValueError):
            fp_store.resolve_sticky_fingerprint()

        # First allocate by email (login stage)
        p_email, did_email = fp_store.resolve_sticky_fingerprint(email="Bridge@Test.com", region="US", sticky=True)
        # Next allocate with both account_id + email -> promotes exact email profile & device_id onto account_id
        fp_store.reset_fingerprint_cache()
        p_bridged, did_bridged = fp_store.resolve_sticky_fingerprint(
            account_id="org_user_42",
            email="bridge@test.com",
            region="US",
            sticky=True,
        )
        self.assertEqual(did_bridged, did_email)
        self.assertEqual(profile_to_json(p_bridged), profile_to_json(p_email))

        # Resolving by account_id alone returns the promoted sticky identity
        fp_store.reset_fingerprint_cache()
        p_aid, did_aid = fp_store.resolve_sticky_fingerprint(account_id="org_user_42", region="US", sticky=True)
        self.assertEqual(did_aid, did_email)
        self.assertEqual(profile_to_json(p_aid), profile_to_json(p_email))

        # resolve_sticky_profile_dict returns extractor schema dict and handles empty email safely
        self.assertEqual(fp_store.resolve_sticky_profile_dict(""), ({}, ""))
        ext_dict, ext_did = fp_store.resolve_sticky_profile_dict("bridge@test.com")
        self.assertEqual(ext_did, did_email)
        self.assertEqual(ext_dict["ua"], p_email.user_agent)
        self.assertEqual(ext_dict["region"], "US")

    def test_bind_account_fingerprint_alias_and_no_overwrite(self):
        src_key = fp_store.email_fingerprint_key("alias@test.com")
        p_src, did_src = fp_store.get_account_fingerprint(src_key, region="US")
        custom_did = "11111111-2222-4333-8444-555555555555"

        self.assertFalse(fp_store.bind_account_fingerprint_alias("", "dst"))
        self.assertFalse(fp_store.bind_account_fingerprint_alias("missing_src", "dst"))
        self.assertTrue(fp_store.bind_account_fingerprint_alias(src_key, "acct_alias_dst", device_id=custom_did))
        # Second bind onto existing target must return False and preserve existing record
        self.assertFalse(fp_store.bind_account_fingerprint_alias(src_key, "acct_alias_dst"))

        fp_store.reset_fingerprint_cache()
        p_dst, did_dst = fp_store.get_account_fingerprint("acct_alias_dst", region="US")
        self.assertEqual(did_dst, custom_did)
        self.assertNotEqual(did_dst, did_src)
        self.assertEqual(profile_to_json(p_dst), profile_to_json(p_src))

    def test_double_encoded_legacy_sqlite_row_readable_and_migrated_by_optimize(self):
        fp_store._ensure_db_initialized()
        prof_read = random_profile(region="GB")
        prof_read.device_name, prof_read.mac_address = fp_store._device_identity("legacy_read", prof_read.platform_os)
        ak_read = fp_store._account_key("legacy_read")
        did_read = fp_store._device_id("legacy_read")

        prof_opt = random_profile(region="GB")
        prof_opt.device_name, prof_opt.mac_address = fp_store._device_identity("legacy_opt", prof_opt.platform_os)
        ak_opt = fp_store._account_key("legacy_opt")
        did_opt = fp_store._device_id("legacy_opt")

        conn = sqlite3.connect(fp_store.DB_STORE_PATH)
        try:
            conn.execute(
                """
                INSERT INTO account_fingerprints (account_key, device_id, fingerprint_id, profile_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                """,
                (ak_read, did_read, "stale_fid", json.dumps(profile_to_json(prof_read))),
            )
            conn.execute(
                """
                INSERT INTO account_fingerprints (account_key, device_id, fingerprint_id, profile_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                """,
                (ak_opt, did_opt, fp_store._profile_id(prof_opt, did_opt), json.dumps(profile_to_json(prof_opt))),
            )
            conn.execute(
                """
                INSERT INTO account_fingerprints (account_key, device_id, fingerprint_id, profile_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                """,
                ("corrupt_key", did_read, "bad", "{not-valid-json"),
            )
            conn.commit()
        finally:
            conn.close()

        # 1) Reading double-encoded JSON row transparently succeeds
        fp_store.reset_fingerprint_cache()
        loaded_prof, loaded_did = fp_store.get_account_fingerprint("legacy_read", region="GB")
        self.assertEqual(loaded_did, did_read)
        self.assertEqual(loaded_prof.region, "GB")

        # 2) optimize_fingerprint_store normalizes untouched double-encoded row into single-layer JSON & preserves GB region
        fp_store.reset_fingerprint_cache()
        report = fp_store.optimize_fingerprint_store(region="")
        self.assertEqual(report["scanned"], 3)
        self.assertEqual(report["migrated"], 1)
        self.assertEqual(report["invalid"], 1)

        conn = sqlite3.connect(fp_store.DB_STORE_PATH)
        try:
            stored_json = conn.execute(
                "SELECT profile_json FROM account_fingerprints WHERE account_key = ?", (ak_opt,)
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertTrue(stored_json.startswith("{"))
        self.assertIsInstance(json.loads(stored_json), dict)
        reloaded_opt = profile_from_json(stored_json)
        self.assertIsNotNone(reloaded_opt)
        self.assertEqual(reloaded_opt.region, "GB")

    def test_legacy_json_store_seeds_empty_sqlite_on_first_init(self):
        prof = random_profile(region="DE")
        prof.device_name, prof.mac_address = fp_store._device_identity("seed_user", prof.platform_os)
        ak = fp_store._account_key("seed_user")
        did = fp_store._device_id("seed_user")
        legacy_payload = {
            "version": 3,
            "accounts": {
                ak: {
                    "device_id": did,
                    "fingerprint_id": fp_store._profile_id(prof, did),
                    "profile": json.dumps(profile_to_json(prof)),
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                }
            },
        }
        fp_store.STORE_PATH.write_text(json.dumps(legacy_payload), encoding="utf-8")
        fp_store.reset_fingerprint_cache()

        seeded_prof, seeded_did = fp_store.get_account_fingerprint("seed_user", region="DE")
        self.assertEqual(seeded_did, did)
        self.assertEqual(seeded_prof.region, "DE")
        self.assertEqual(profile_to_json(seeded_prof), profile_to_json(prof))

    def test_tls_override_client_hints_and_stripe_identity_merge(self):
        base_fp = {"platform": "Windows", "major": "146", "summary": "base"}
        with patch("engines.protocol_login_core.fingerprint_store.is_impersonate_supported", return_value=True):
            ff = fp_store.apply_tls_override(base_fp, "firefox147")
            self.assertIn("Firefox/147.0", ff["ua"])
            self.assertEqual(ff["sec_ch_ua"], "")
            self.assertEqual(fp_store.chromium_client_hint_headers(ff), {})

            saf = fp_store.apply_tls_override(base_fp, "safari184")
            self.assertEqual(saf["platform"], "macOS")
            self.assertIn("Version/18.4 Safari/605.1.15", saf["ua"])
            self.assertEqual(fp_store.chromium_client_hint_headers(saf), {})

            edg = fp_store.apply_tls_override(base_fp, "edge146")
            self.assertIn("Edg/146.0.0.0", edg["ua"])
            hints = fp_store.chromium_client_hint_headers(edg, high_entropy=True)
            self.assertIn("Microsoft Edge", hints["sec-ch-ua"])
            self.assertIn("sec-ch-ua-full-version-list", hints)

        with patch("engines.protocol_login_core.fingerprint_store.is_impersonate_supported", return_value=False):
            unchanged = fp_store.apply_tls_override(base_fp, "firefox999")
            self.assertEqual(unchanged, base_fp)

        # Stripe identity 1-to-1 merge persistence
        self.assertEqual(fp_store.load_account_stripe_identity("acct_stripe_1"), {})
        fp_store.save_account_stripe_identity("acct_stripe_1", guid="g-1", muid="m-1")
        fp_store.save_account_stripe_identity("acct_stripe_1", m_cookie="mc-1")
        self.assertEqual(
            fp_store.load_account_stripe_identity("acct_stripe_1"),
            {"guid": "g-1", "muid": "m-1", "m_cookie": "mc-1"},
        )


def _build_fake_wreq_module():
    """Build an in-memory fake wreq module matching the surface used by WreqSession/WreqCookies."""

    class _TimeoutError(Exception):
        pass

    class _ProxyConnectionError(Exception):
        pass

    class _ConnectionError(Exception):
        pass

    class _ConnectionResetError(Exception):
        pass

    class _TlsError(Exception):
        pass

    class _RequestError(Exception):
        pass

    class _Profile:
        Chrome146 = "PROFILE_CHROME_146"
        Firefox147 = "PROFILE_FIREFOX_147"
        Safari18_4 = "PROFILE_SAFARI_18_4"
        Safari26 = "PROFILE_SAFARI_26"

    class _Method:
        GET = "GET"
        POST = "POST"
        PATCH = "PATCH"
        PUT = "PUT"
        DELETE = "DELETE"

    class _Cookie:
        def __init__(self, name, value, domain="", path="/", secure=True, http_only=False):
            self.name = name
            self.value = value
            self.domain = domain
            self.path = path
            self.secure = secure
            self.http_only = http_only

    class _Jar:
        def __init__(self):
            self._items: list[_Cookie] = []
            self.added: list[tuple[_Cookie, str]] = []

        def add(self, cookie, origin):
            self.added.append((cookie, origin))
            self._items = [
                c for c in self._items
                if not (c.name == cookie.name and c.domain == cookie.domain and c.path == cookie.path)
            ]
            self._items.append(cookie)

        def get_all(self):
            return list(self._items)

        def clear(self):
            self._items.clear()

    class _RedirectPolicy:
        @staticmethod
        def limited(n):
            return ("limited", n)

        @staticmethod
        def none():
            return ("none", 0)

    class _Proxy:
        @staticmethod
        def all(url):
            return ("proxy_all", url)

    class _RawResp:
        def __init__(self, status=200, url="https://example.test/ok", headers=None, body=b'{"ok":true}'):
            self.status = SimpleNamespace(as_int=lambda: status)
            self.url = url
            self.headers = headers or [
                (b"Content-Type", b"application/json; charset=utf-8"),
                (b"Set-Cookie", b"a=1"),
                (b"Set-Cookie", b"b=2"),
            ]
            self._body = body

        def bytes(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    state = {"clients": [], "next_response": None, "next_error": None}

    class _Client:
        def __init__(self, **kwargs):
            self.init_kwargs = kwargs
            self.requests: list[tuple[str, str, dict]] = []
            self.closed = False
            state["clients"].append(self)

        def request(self, method, url, **options):
            self.requests.append((method, url, options))
            if state["next_error"] is not None:
                err = state["next_error"]
                state["next_error"] = None
                raise err
            resp = state["next_response"] or _RawResp()
            state["next_response"] = None
            return resp

        def __exit__(self, *_a):
            self.closed = True
            return False

    mod = SimpleNamespace(
        Profile=_Profile,
        Method=_Method,
        Cookie=_Cookie,
        Jar=_Jar,
        redirect=SimpleNamespace(Policy=_RedirectPolicy),
        Proxy=_Proxy,
        TimeoutError=_TimeoutError,
        ProxyConnectionError=_ProxyConnectionError,
        ConnectionError=_ConnectionError,
        ConnectionResetError=_ConnectionResetError,
        TlsError=_TlsError,
        RequestError=_RequestError,
    )
    return mod, _Client, _RawResp, state


class HttpBackendUnitTests(unittest.TestCase):
    def test_normalization_browser_family_safari_candidates_and_labels(self):
        self.assertEqual(http_backend.normalize_http_client("WREQ"), "wreq")
        self.assertEqual(http_backend.normalize_http_client("curl_cffi"), "curl_cffi")
        self.assertEqual(http_backend.normalize_http_client("unknown"), "curl_cffi")
        self.assertEqual(http_backend.normalize_http_client(None), "curl_cffi")

        self.assertTrue(http_backend.is_chromium_impersonate("chrome146"))
        self.assertTrue(http_backend.is_chromium_impersonate("edge146"))
        self.assertFalse(http_backend.is_chromium_impersonate("firefox147"))
        self.assertFalse(http_backend.is_chromium_impersonate("safari184"))
        self.assertFalse(http_backend.is_chromium_impersonate("", "Mozilla/5.0 Firefox/147.0"))
        self.assertFalse(http_backend.is_chromium_impersonate("", "Mozilla/5.0 Version/18.4 Safari/605.1.15"))
        self.assertTrue(http_backend.is_chromium_impersonate("", "Mozilla/5.0 Chrome/146.0 Safari/537.36"))

        self.assertEqual(http_backend._safari_wreq_candidates("184"), ("safari18_4",))
        self.assertEqual(http_backend._safari_wreq_candidates("260"), ("safari26_0", "safari26"))
        self.assertEqual(http_backend._safari_wreq_candidates("26_4"), ("safari26_4",))
        self.assertEqual(http_backend._safari_wreq_candidates("18_4_ios"), ("safariios18_4",))

        self.assertEqual(http_backend._format_impersonate_label("chrome146"), "Chrome 146 (chrome146)")
        self.assertEqual(http_backend._format_impersonate_label("safari184"), "Safari 18.4 (safari184)")
        self.assertEqual(http_backend._format_impersonate_label("safari26_4"), "Safari 26.4 (safari26_4)")

    def test_create_protocol_session_curl_fallback_and_plain_requests_fallback(self):
        created: list[str] = []

        class _FakeCurlSession:
            def __init__(self, impersonate=""):
                created.append(impersonate)
                if impersonate == "bad_preset":
                    raise ValueError("unsupported preset")
                self.impersonate = impersonate
                self.trust_env = True
                self.proxies = {}

        fake_curl_mod = SimpleNamespace(Session=_FakeCurlSession)
        with patch.object(http_backend, "curl_requests", fake_curl_mod):
            s = http_backend.create_protocol_session("bad_preset", proxy="http://127.0.0.1:7890")
            self.assertEqual(created, ["bad_preset", "chrome146"])
            self.assertEqual(s.impersonate, "chrome146")
            self.assertFalse(s.trust_env)
            self.assertEqual(s.proxies, {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})

        # When curl_requests is unavailable -> falls back to plain requests.Session
        with patch.object(http_backend, "curl_requests", None):
            s_plain = http_backend.create_protocol_session("chrome146", proxy="http://p:1")
            self.assertIsInstance(s_plain, requests.Session)
            self.assertFalse(s_plain.trust_env)
            self.assertEqual(s_plain.proxies["https"], "http://p:1")
            s_plain.close()

        # When neither curl_cffi nor requests is available -> ProtocolBackendError
        with (
            patch.object(http_backend, "curl_requests", None),
            patch.object(http_backend, "plain_requests", None),
        ):
            with self.assertRaises(http_backend.ProtocolBackendError):
                http_backend.create_protocol_session("chrome146")

    def test_wreq_session_delegation_cookies_options_response_and_errors(self):
        fake_mod, fake_client_cls, fake_raw_resp, state = _build_fake_wreq_module()
        http_backend._WREQ_PROFILE_MAP_CACHE = (None, {})

        with (
            patch.object(http_backend, "wreq_module", return_value=fake_mod),
            patch.object(http_backend, "wreq_client_class", return_value=fake_client_cls),
        ):
            # Profile resolution including Safari mapping
            self.assertEqual(http_backend.wreq_profile("chrome146"), "PROFILE_CHROME_146")
            self.assertEqual(http_backend.wreq_profile("safari184"), "PROFILE_SAFARI_18_4")
            self.assertEqual(http_backend.wreq_profile("safari260"), "PROFILE_SAFARI_26")
            self.assertIsNone(http_backend.wreq_profile("chrome999"))
            self.assertTrue(http_backend.is_impersonate_supported("firefox147", "wreq"))
            self.assertFalse(http_backend.is_impersonate_supported("chrome999", "wreq"))

            # Unsupported preset raises ProtocolBackendError
            with self.assertRaises(http_backend.ProtocolBackendError):
                http_backend.create_protocol_session("chrome999", http_client="wreq")

            # Construct via factory
            sess = http_backend.create_protocol_session(
                "chrome146",
                proxy="http://127.0.0.1:8080",
                http_client="wreq",
            )
            self.assertIsInstance(sess, http_backend.WreqSession)
            client = state["clients"][-1]
            self.assertEqual(client.init_kwargs["emulation"], "PROFILE_CHROME_146")

            # WreqCookies set/get/get_dict/write-through jar/clear
            with self.assertRaises(ValueError):
                sess.cookies.set("k", "v", domain="")
            sess.cookies.set("sid", "abc", domain=".openai.com", path="/", secure=True)
            self.assertEqual(sess.cookies.get("sid"), "abc")
            self.assertEqual(sess.cookies.get_dict(), {"sid": "abc"})
            # Write-through via .jar.set(...) mirrors into native wreq.Jar
            jar = sess.cookies.jar
            jar.set("mirrored", "yes", domain="chatgpt.com", path="/")
            self.assertEqual(sess.cookies.get("mirrored"), "yes")

            # Header merge (case-insensitive + None removal), repeated-key tuple data, timeout tuple, redirect, proxy
            sess.headers["User-Agent"] = "BaseUA/1"
            sess.headers["X-Drop"] = "gone"
            resp = sess.post(
                "https://api.stripe.com/v1/checkout",
                headers={"user-agent": "ReqUA/2", "X-Drop": None, "X-Extra": "1"},
                params={"expand": "1"},
                data=[("line_items[0][qty]", "1"), ("line_items[0][qty]", "2")],
                cookies={"c1": "v1"},
                timeout=(5, 20),
                allow_redirects=False,
                impersonate="chrome146",
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json(), {"ok": True})
            self.assertEqual(resp.headers["Set-Cookie"], "a=1, b=2")
            self.assertEqual(len(resp._raw_headers_list), 3)

            method, url, opts = client.requests[-1]
            self.assertEqual(method, "POST")
            self.assertEqual(url, "https://api.stripe.com/v1/checkout")
            self.assertEqual(opts["headers"]["user-agent"], "ReqUA/2")
            self.assertNotIn("X-Drop", opts["headers"])
            self.assertEqual(opts["headers"]["Content-Type"], "application/x-www-form-urlencoded")
            self.assertIn("line_items%5B0%5D%5Bqty%5D=1&line_items%5B0%5D%5Bqty%5D=2", opts["body"])
            self.assertEqual(opts["query"], {"expand": "1"})
            self.assertEqual(opts["cookies"], {"c1": "v1"})
            self.assertEqual(opts["timeout"], timedelta(seconds=20))
            self.assertEqual(opts["read_timeout"], timedelta(seconds=20))
            self.assertEqual(opts["redirect"], ("none", 0))
            self.assertEqual(opts["proxy"], ("proxy_all", "http://127.0.0.1:8080"))

            # Mapping data -> form; json payload; verb helpers
            sess.patch("https://example.test/p", data={"a": "1"}, json={"j": True})
            self.assertEqual(client.requests[-1][0], "PATCH")
            self.assertEqual(client.requests[-1][2]["form"], [("a", "1")])
            self.assertEqual(client.requests[-1][2]["json"], {"j": True})

            # Mismatched impersonate / unsupported kwarg / unsupported verb
            with self.assertRaises(http_backend.ProtocolBackendError):
                sess.get("https://example.test", impersonate="firefox147")
            with self.assertRaises(TypeError):
                sess.get("https://example.test", unknown_option=123)
            with self.assertRaises(TypeError):
                sess.request("BREW", "https://example.test")

            # Exception translation: TimeoutError -> requests.exceptions.Timeout, TlsError -> ConnectionError
            state["next_error"] = fake_mod.TimeoutError("timed out")
            with self.assertRaises(requests.exceptions.Timeout):
                sess.get("https://example.test/t")

            state["next_error"] = fake_mod.TlsError("handshake failed")
            with self.assertRaises(requests.exceptions.ConnectionError):
                sess.delete("https://example.test/d")

            # Clear cookies & close session -> subsequent request fails with ProtocolBackendError
            sess.cookies.clear()
            self.assertEqual(sess.cookies.get_dict(), {})
            sess.close()
            self.assertTrue(client.closed)
            with self.assertRaises(http_backend.ProtocolBackendError):
                sess.put("https://example.test/after-close")

        # Missing wreq raises ProtocolBackendError
        with (
            patch.object(http_backend, "wreq_module", return_value=None),
            patch.object(http_backend, "wreq_client_class", return_value=None),
        ):
            with self.assertRaises(http_backend.ProtocolBackendError):
                http_backend.WreqSession()


if __name__ == "__main__":
    unittest.main()
