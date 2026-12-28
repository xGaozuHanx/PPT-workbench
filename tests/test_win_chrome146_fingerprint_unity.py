from __future__ import annotations

import unittest

from adapters import chatgpt_http_transport
from adapters import codex_agent
from core import core_utils
from adapters import openai_auth
from adapters import rebind_service
from adapters import token_checker
from engines.protocol_login_core import register_profile


class TestWinChrome146FingerprintUnity(unittest.TestCase):
    def test_canonical_constants_match_win_chrome_146(self):
        self.assertEqual(core_utils.WIN_CHROME_MAJOR, "146")
        self.assertEqual(core_utils.WIN_CHROME_IMPERSONATE, "chrome146")
        self.assertEqual(core_utils.WIN_CHROME_IMPERSONATE_FALLBACKS[0], "chrome146")
        self.assertIn("Windows NT 10.0; Win64; x64", core_utils.WIN_CHROME_USER_AGENT)
        self.assertIn("Chrome/146.0.0.0", core_utils.WIN_CHROME_USER_AGENT)
        self.assertEqual(core_utils.DEFAULT_USER_AGENT, core_utils.WIN_CHROME_USER_AGENT)
        self.assertIn('"Google Chrome";v="146"', core_utils.WIN_CHROME_SEC_CH_UA)
        self.assertIn('"Chromium";v="146"', core_utils.WIN_CHROME_SEC_CH_UA)
        self.assertEqual(core_utils.WIN_CHROME_SEC_CH_UA_PLATFORM, '"Windows"')
        self.assertEqual(core_utils.WIN_CHROME_ACCEPT_LANGUAGE, "en-US,en;q=0.9")
        self.assertEqual(core_utils.WIN_CHROME_OAI_LANGUAGE, "en-US")

    def test_open_win_chrome_curl_session_prefers_chrome146_and_falls_back(self):
        seen: list[str | None] = []

        class FakeSession:
            def __init__(self, impersonate=None):
                seen.append(impersonate)
                if impersonate == "chrome146":
                    raise ValueError("chrome146 unsupported in mock")
                self.impersonate = impersonate
                self.trust_env = True
                self.proxies = {}

        sess = core_utils.open_win_chrome_curl_session(
            FakeSession,
            proxy_url="http://127.0.0.1:8080",
        )
        self.assertEqual(seen[:2], ["chrome146", "chrome145"])
        self.assertEqual(sess.impersonate, "chrome145")
        self.assertFalse(sess.trust_env)
        self.assertEqual(sess.proxies["https"], "http://127.0.0.1:8080")

    def test_chatgpt_http_transport_aligned_with_win_chrome_146(self):
        sess = chatgpt_http_transport.build_chatgpt_session("eyJhbGciOiJub25lIn0.e30.sig")
        try:
            self.assertEqual(sess.headers.get("User-Agent"), core_utils.WIN_CHROME_USER_AGENT)
            self.assertEqual(sess.headers.get("sec-ch-ua"), core_utils.WIN_CHROME_SEC_CH_UA)
            self.assertEqual(sess.headers.get("sec-ch-ua-platform"), '"Windows"')
            self.assertEqual(sess.headers.get("Accept-Language"), "en-US,en;q=0.9")
            self.assertEqual(sess.headers.get("oai-language"), "en-US")
            self.assertFalse(getattr(sess, "trust_env", True))
        finally:
            close = getattr(sess, "close", None)
            if callable(close):
                close()

    def test_token_checker_and_rebind_language_headers_match_session(self):
        for hdrs in (token_checker.ME_HEADERS, token_checker.PROMO_HEADERS, token_checker.V4_HEADERS):
            self.assertEqual(hdrs.get("Accept-Language"), "en-US,en;q=0.9")
            self.assertNotIn("User-Agent", hdrs)

        class DummySession:
            def close(self):
                pass

        client = rebind_service.RebindProtocolClient("eyJhbGciOiJub25lIn0.e30.sig", {}, session=DummySession())
        rebind_headers = client._headers("/backend-api/accounts/change_email/eligibility")
        self.assertEqual(rebind_headers.get("oai-language"), "en-US")

    def test_openai_auth_headers_and_sentinel_fp_aligned(self):
        hdrs = openai_auth.openai_browser_headers()
        self.assertEqual(hdrs["user-agent"], core_utils.WIN_CHROME_USER_AGENT)
        self.assertEqual(hdrs["accept-language"], "en-US,en;q=0.9")
        self.assertEqual(hdrs["sec-ch-ua"], core_utils.WIN_CHROME_SEC_CH_UA)
        self.assertEqual(hdrs["sec-ch-ua-platform"], '"Windows"')

        fp = openai_auth.collect_sentinel_fingerprint_data("test-sid")
        self.assertEqual(fp[4], core_utils.WIN_CHROME_USER_AGENT)
        self.assertEqual(fp[7], "en-US")
        self.assertEqual(fp[8], "en-US,en")
        self.assertNotIn("zh-CN", str(fp[10]))

    def test_codex_agent_aligned(self):
        self.assertEqual(codex_agent.IMPERSONATE, "chrome146")
        self.assertEqual(codex_agent.CHROME_VERSION, "146")
        self.assertEqual(codex_agent.USER_AGENT, core_utils.WIN_CHROME_USER_AGENT)
        self.assertEqual(codex_agent.BROWSER_HEADERS["sec-ch-ua-platform"], '"Windows"')
        self.assertEqual(codex_agent.BROWSER_HEADERS["accept-language"], "en-US,en;q=0.9")

    def test_edge_windows_profile_default_region_has_matching_locale_and_timezone(self):
        prof = register_profile.edge_windows_profile()
        self.assertEqual(prof.platform_os, "Windows")
        self.assertEqual(prof.chrome_major, 146)
        self.assertTrue(prof.language.startswith("en-"))
        self.assertTrue(prof.timezone_id.startswith("America/"), f"unexpected timezone_id={prof.timezone_id}")


if __name__ == "__main__":
    unittest.main()
