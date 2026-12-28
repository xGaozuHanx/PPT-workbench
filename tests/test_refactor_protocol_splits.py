"""Compatibility, monkeypatch, and architecture verification tests for protocol/browser monolith splits."""
from __future__ import annotations

import json
import py_compile
import threading
import unittest
import warnings
from pathlib import Path
from unittest.mock import Mock, patch

from engines import register_worker
from core.app_models import MailAccount
from engines.protocol_login_core import (
    cookie_refresh,
    login_challenges,
    login_flow,
    login_helpers,
    protocol_login,
    register_profile,
    register_profile_data,
)
from engines.register_worker import OpenAIRegisterPayLinkWorker
from engines.register_worker_pkg import (
    security_browser,
    security_browser_account,
    security_browser_mfa,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class SplitArchitectureMetricsTests(unittest.TestCase):
    def _line_count(self, rel_path: str) -> int:
        return len((REPO_ROOT / rel_path).read_text(encoding="utf-8").splitlines())

    def test_split_line_count_budgets_and_no_monster_files(self):
        # Original monoliths trimmed substantially:
        # protocol_login.py: 2826 -> <600
        # register_profile.py: 1926 -> <963 (>50% reduction)
        # security_browser.py: 2184 -> <600
        self.assertLess(self._line_count("engines/protocol_login_core/protocol_login.py"), 600)
        self.assertLess(self._line_count("engines/protocol_login_core/register_profile.py"), 963)
        self.assertLess(self._line_count("engines/register_worker_pkg/security_browser.py"), 600)

        # Every split module stays well below 1500 lines
        all_split_files = (
            "engines/protocol_login_core/protocol_login.py",
            "engines/protocol_login_core/login_helpers.py",
            "engines/protocol_login_core/login_challenges.py",
            "engines/protocol_login_core/login_flow.py",
            "engines/protocol_login_core/cookie_refresh.py",
            "engines/protocol_login_core/register_profile.py",
            "engines/protocol_login_core/register_profile_data.py",
            "engines/register_worker_pkg/security_browser.py",
            "engines/register_worker_pkg/security_browser_account.py",
            "engines/register_worker_pkg/security_browser_mfa.py",
        )
        for rel in all_split_files:
            lines = self._line_count(rel)
            self.assertLess(lines, 1500, f"{rel} exceeded 1500 lines ({lines})")

    def test_zero_syntax_warnings_across_all_split_modules(self):
        all_split_files = (
            "engines/protocol_login_core/protocol_login.py",
            "engines/protocol_login_core/login_helpers.py",
            "engines/protocol_login_core/login_challenges.py",
            "engines/protocol_login_core/login_flow.py",
            "engines/protocol_login_core/cookie_refresh.py",
            "engines/protocol_login_core/register_profile.py",
            "engines/protocol_login_core/register_profile_data.py",
            "engines/register_worker_pkg/security_browser.py",
            "engines/register_worker_pkg/security_browser_account.py",
            "engines/register_worker_pkg/security_browser_mfa.py",
            "tests/test_refactor_protocol_splits.py",
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            for rel in all_split_files:
                py_compile.compile(str(REPO_ROOT / rel), doraise=True)


class ProtocolLoginSplitCompatibilityTests(unittest.TestCase):
    def test_protocol_login_reexports_all_public_and_cross_module_private_symbols(self):
        required_symbols = (
            "AUTH",
            "CHATGPT",
            "TIMEOUT",
            "DEFAULT_STEP_TIMEOUT",
            "DEFAULT_LOGIN_RETRY_COUNT",
            "MAX_HOPS",
            "ProtocolLoginError",
            "ProtocolLoginCancelled",
            "SessionBundle",
            "Trace",
            "time",
            "_STALE_CF_COOKIES",
            "_SESSION_COOKIE",
            "_LANG",
            "_redact",
            "_b32_decode",
            "totp_code",
            "_totp_code",
            "email_from_access_token",
            "account_id_from_access_token",
            "parse_session_bundle",
            "_lang_pair",
            "_select_tls_target",
            "create_login_session",
            "_get_with_retry",
            "_json",
            "_page",
            "_expect",
            "_api_headers",
            "_nav_headers",
            "_cookie",
            "_read_session_cookies",
            "_has_session_cookie",
            "_seed_device_cookie",
            "_is_mfa_challenge",
            "_mfa_challenge",
            "_safe_url_tag",
            "_ensure_authorize_context",
            "_workspace_id",
            "_unified_session_ids_from_cookie",
            "_select_callback_account",
            "_select_workspace",
            "export_storage_state_json",
            "_jwt_exp_unix",
            "_sleep_cancellable",
            "_trigger_email_otp_send",
            "_complete_email_otp_challenge",
            "_complete_totp_challenge",
            "_is_workspace_interstitial_path",
            "_walk_to_chatgpt",
            "login_session",
            "refresh_session_via_cookies",
            "extract_totp_secret",
            "parse_account_lines",
            "_mask_proxy",
            "_lock_single_login_proxy",
            "_build_login_fingerprint_for_account",
            "login_batch",
        )
        for name in required_symbols:
            self.assertTrue(hasattr(protocol_login, name), f"protocol_login missing symbol: {name}")

        # Verify module ownership separation
        self.assertIs(protocol_login.totp_code, login_helpers.totp_code)
        self.assertIs(protocol_login._complete_totp_challenge, login_challenges._complete_totp_challenge)
        self.assertIs(protocol_login.login_session, login_flow.login_session)
        self.assertIs(protocol_login.refresh_session_via_cookies, cookie_refresh.refresh_session_via_cookies)
        self.assertIs(protocol_login.login_batch, cookie_refresh.login_batch)

    def test_monkeypatch_facade_propagates_to_login_helpers_and_challenges(self):
        # 1) Patching protocol_login.totp_code & time affects _totp_code in login_helpers
        slept: list[float] = []
        with (
            patch.object(protocol_login, "totp_code", return_value="987654") as mock_totp,
            patch("engines.protocol_login_core.protocol_login.time.time", return_value=28.0),
            patch("engines.protocol_login_core.protocol_login.time.sleep", side_effect=slept.append),
        ):
            code = protocol_login._totp_code("JBSWY3DPEHPK3PXP")
        self.assertEqual(code, "987654")
        self.assertEqual(slept, [3])
        mock_totp.assert_called_once_with("JBSWY3DPEHPK3PXP")

        # 2) Patching protocol_login._trigger_email_otp_send affects _complete_email_otp_challenge
        http = Mock()
        ok_resp = Mock(status_code=200, text='{"continue_url":"https://chatgpt.com/"}', headers={})
        ok_resp.json.return_value = {"continue_url": "https://chatgpt.com/"}
        http.post.return_value = ok_resp
        with patch.object(
            protocol_login,
            "_trigger_email_otp_send",
            return_value=("https://auth.openai.com/email-verification", 2000.0),
        ) as mock_send:
            seen_ts: list[float] = []
            _kind, nxt, _data = protocol_login._complete_email_otp_challenge(
                "UA",
                http,
                lambda ts: (seen_ts.append(ts), "123456")[1],
                "https://auth.openai.com/email-verification",
                min_timestamp=1500.0,
                trigger_send=True,
            )
        mock_send.assert_called_once()
        self.assertEqual(seen_ts, [2000.0])
        self.assertEqual(nxt, "https://chatgpt.com/")

    def test_monkeypatch_facade_propagates_to_cookie_refresh_and_batch(self):
        # Patching protocol_login.login_session propagates to login_batch when login_runner is omitted
        fake_session = {
            "accessToken": "tok-patched",
            "sessionToken": "sess-patched",
            "oai-did": "did-patched",
            "expires": "2028-01-01T00:00:00Z",
        }
        with patch.object(protocol_login, "login_session", return_value=fake_session) as mock_login:
            out = protocol_login.login_batch(
                "user@example.com----Pass123!----JBSWY3DPEHPK3PXP",
                max_workers=1,
                sticky_fingerprint=False,
            )
        self.assertTrue(out["ok"])
        self.assertEqual(out["succeeded"], 1)
        self.assertEqual(out["items"][0]["access_token"], "tok-patched")
        mock_login.assert_called_once()

        # Patching protocol_login.create_login_session & _walk_to_chatgpt propagates to refresh_session_via_cookies
        fake_http = Mock()
        fake_http.headers = {"user-agent": "UA"}
        fake_http.cookies = Mock()
        fake_http.cookies.jar = []
        csrf_resp = Mock(status_code=200, headers={})
        csrf_resp.json.return_value = {"csrfToken": "c-1"}
        sess_resp = Mock(status_code=200, headers={})
        sess_resp.json.return_value = {"accessToken": "at-fresh-nonjwt"}
        fake_http.get.side_effect = [csrf_resp, sess_resp]
        signin_resp = Mock(status_code=200, headers={})
        signin_resp.json.return_value = {"url": "https://auth.openai.com/oauth/authorize"}
        fake_http.post.return_value = signin_resp

        storage_state = json.dumps({
            "cookies": [{"name": "__Host-usc_test", "value": "v", "domain": "auth.openai.com", "path": "/"}]
        })
        with (
            patch.object(protocol_login, "create_login_session", return_value=fake_http) as mock_create,
            patch.object(
                protocol_login,
                "_walk_to_chatgpt",
                return_value={"hops": ["chatgpt.com/:200"], "last_url": "https://chatgpt.com/", "last_status": 200, "mfa_resolved": False},
            ) as mock_walk,
        ):
            refreshed = protocol_login.refresh_session_via_cookies(storage_state)
        mock_create.assert_called_once()
        mock_walk.assert_called_once()
        self.assertEqual(refreshed["access_token"], "at-fresh-nonjwt")
        fake_http.close.assert_called_once()


class RegisterProfileSplitCompatibilityTests(unittest.TestCase):
    def test_register_profile_reexports_all_static_data_tables_by_identity(self):
        data_symbols = (
            "_REALISTIC_MAJORS",
            "_WINDOWS_UA_PLATFORM",
            "_MAC_UA_PLATFORMS",
            "_LOCALES_GENERIC",
            "_LOCALES_BY_REGION",
            "_HISTORY_LENGTHS",
            "_HARDWARE_PERSONAS",
            "_TIMEZONES_BY_REGION",
            "_TIMEZONES_DEFAULT",
            "_IANA_BY_REGION",
            "_EXTRA_VALID_IANA_BY_REGION",
            "_TLS_CHROME_AVAILABLE",
            "_TLS_CHROME_SPECIAL",
            "_TLS_FIREFOX_AVAILABLE",
            "_TLS_CLIENT_CHROME_AVAILABLE",
            "_TLS_CLIENT_FIREFOX_AVAILABLE",
            "_NAMES_EN",
            "_NAMES_BY_REGION",
        )
        for name in data_symbols:
            self.assertTrue(hasattr(register_profile, name), f"register_profile missing {name}")
            self.assertTrue(hasattr(register_profile_data, name), f"register_profile_data missing {name}")
            self.assertIs(getattr(register_profile, name), getattr(register_profile_data, name))

    def test_profile_builders_validation_serialization_and_localized_names(self):
        for builder_kwargs in (
            {"region": "JP", "browser": "chrome", "platform_os": "Windows"},
            {"region": "US", "browser": "edge", "platform_os": "Windows"},
            {"region": "DE", "browser": "chrome", "platform_os": "macOS"},
        ):
            prof = register_profile.random_profile(**builder_kwargs)
            val = register_profile.validate_profile(prof)
            self.assertTrue(val.valid, f"Invalid profile {builder_kwargs}: {val.errors}")
            restored = register_profile.profile_from_json(register_profile.profile_to_json(prof))
            self.assertEqual(restored, prof)

        edge_prof = register_profile.edge_windows_profile(region="JP")
        self.assertTrue(register_profile.validate_profile(edge_prof).valid)
        ff_prof = register_profile.firefox_windows_profile(region="US")
        self.assertTrue(register_profile.validate_profile(ff_prof).valid)
        self.assertEqual(ff_prof.sec_ch_ua, "")

        # Language fallback mapping via _LANG_PREFIX_TO_REGION
        for lang, expected_region in (
            ("ja-JP", "JP"),
            ("ko-KR", "KR"),
            ("zh-TW", "TW"),
            ("zh-HK", "HK"),
            ("zh-CN", "CN"),
            ("de-DE", "DE"),
            ("fr-FR", "FR"),
            ("ar-AE", "AE"),
        ):
            first, last = register_profile.random_person_name(language=lang)
            first_pool, last_pool = register_profile._NAMES_BY_REGION[expected_region]
            self.assertIn(first, first_pool)
            self.assertIn(last, last_pool)


class SecurityBrowserSplitCompatibilityTests(unittest.TestCase):
    def test_security_browser_mixin_hierarchy_and_method_completeness(self):
        self.assertTrue(issubclass(security_browser.SecurityBrowserMixin, security_browser_account.SecurityBrowserAccountMixin))
        self.assertTrue(issubclass(security_browser.SecurityBrowserMixin, security_browser_mfa.SecurityBrowserMfaMixin))
        self.assertTrue(issubclass(OpenAIRegisterPayLinkWorker, security_browser.SecurityBrowserMixin))

        expected_methods = (
            # Facade entrypoints
            "configure_account_security_from_saved_session",
            "_relogin_security_context",
            "_live_page_for_security",
            "open_account_from_saved_session",
            # Account & settings navigation
            "_settings_surface_text",
            "_settings_controls_summary",
            "_page_controls_summary",
            "_click_settings_entry",
            "_open_sidebar_if_collapsed",
            "_click_profile_menu_launcher",
            "_click_profile_menu_button",
            "_security_section_visible",
            "_settings_section_selected",
            "_scroll_settings_content",
            "_click_security_control",
            "_click_settings_row_action",
            "_dismiss_chatgpt_notice_dialogs",
            "_open_chatgpt_settings_section",
            "_password_field_role",
            "_editable_password_inputs",
            "_fill_password_locator",
            "_click_account_password_add_fallback",
            "_click_openai_password_action",
            "_open_openai_password_action",
            "_clear_completed_auth_session",
            "_prepare_password_reset_auth_session",
            "_password_reset_auth_session_value",
            "_has_password_reset_auth_session",
            "_password_reset_auth_route_advanced",
            "_wait_for_password_reset_auth_session_ui",
            "_set_openai_password_via_reset",
            "_set_openai_password",
            # MFA & QR / TOTP
            "_page_indicates_mfa_enabled",
            "_mfa_switch_state",
            "_existing_mfa_result",
            "_find_or_click_mfa_entry",
            "_open_platform_security",
            "_extract_totp_secret_candidates",
            "_install_totp_response_capture",
            "_decode_totp_qr_image",
            "_totp_secret_from_qr_screenshot",
            "_mfa_code_inputs",
            "_submit_mfa_code_form",
            "_looks_like_security_email_verification",
            "_advance_mfa_identity_gate",
            "_handle_security_email_verification_if_visible",
            "_totp_secret_from_page",
            "_enable_openai_authenticator_mfa",
        )
        for name in expected_methods:
            self.assertTrue(hasattr(security_browser.SecurityBrowserMixin, name), f"Missing method: {name}")
            self.assertTrue(hasattr(OpenAIRegisterPayLinkWorker, name), f"Worker missing method: {name}")

    def test_mfa_qr_warning_preserves_security_browser_logger_and_rw_lookup(self):
        w = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        w.account = MailAccount("split@example.test", "", "", "", "")
        w.stop_event = threading.Event()
        w.log = Mock()

        real_import = __import__

        def _block_qr_libs(name, *args, **kwargs):
            if name in ("zxingcpp", "cv2", "pyzbar") or name.startswith("pyzbar."):
                raise ImportError(f"blocked {name}")
            return real_import(name, *args, **kwargs)

        with (
            patch("builtins.__import__", side_effect=_block_qr_libs),
            self.assertLogs("register_worker_pkg.security_browser", level="WARNING") as logs,
        ):
            self.assertEqual(w._decode_totp_qr_image(b"invalid"), "")
        self.assertTrue(any("zxingcpp" in line for line in logs.output))

        # Dynamic _rw() lookup in security_browser_account respects register_worker.CHATGPT_BASE_URL patches
        fake_page = Mock()
        with (
            patch.object(register_worker, "CHATGPT_BASE_URL", "https://custom-chatgpt.example"),
            patch.object(w, "_security_section_visible", return_value=True),
            patch.object(w, "_settings_section_selected", return_value=True),
        ):
            ok = w._open_chatgpt_settings_section(fake_page, "Security")
        self.assertTrue(ok)
        fake_page.goto.assert_called_once_with(
            "https://custom-chatgpt.example/#settings/Security",
            wait_until="domcontentloaded",
            timeout=90000,
        )


if __name__ == "__main__":
    unittest.main()
