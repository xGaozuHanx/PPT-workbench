"""Regression tests for password-reject -> email OTP fallback and clear post-OTP MFA errors."""
from __future__ import annotations

import json
import unittest

from engines.protocol_login_core.login_flow import (
    _LoginFlowContext,
    _complete_login_post_password_challenges,
    _submit_email_and_password_steps,
)
from engines.protocol_login_core.protocol_login import ProtocolLoginError


class _FakeResp:
    def __init__(self, status_code: int, payload=None, *, url: str = "", text: str = ""):
        self.status_code = status_code
        self.url = url
        self.headers: dict[str, str] = {}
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
    def __init__(self, pv_status: int, pv_payload: dict):
        self.pv_status = pv_status
        self.pv_payload = pv_payload

    def get(self, url: str, **_kw):
        return _FakeResp(200, text="ok", url=url)

    def post(self, url: str, **_kw):
        if "/api/accounts/password/verify" in url:
            return _FakeResp(self.pv_status, self.pv_payload, url=url)
        return _FakeResp(200, {}, url=url)


class _DummyTime:
    def time(self) -> float:
        return 1700000000.0

    def sleep(self, _s: float) -> None:
        pass


def _make_ctx(http, *, password: str = "OldPass123!", totp_secret: str = "", email_otp_provider=None, complete_email_otp_fn=None):
    logs: list[str] = []
    ctx = _LoginFlowContext(
        email="user@example.com",
        password=password,
        totp_secret=totp_secret,
        proxy="",
        did="did-1",
        session_logging_id="slid-1",
        fingerprint_profile=None,
        eff_retries=1,
        eff_timeout=15.0,
        eff_post_timeout=15.0,
        auth_base="https://auth.openai.com",
        chatgpt_base="https://chatgpt.com",
        time_mod=_DummyTime(),
        get_retry_fn=lambda h, u, **kw: h.get(u, **kw),
        complete_totp_fn=lambda *a, **k: ("", ""),
        complete_email_otp_fn=complete_email_otp_fn or (lambda *a, **k: ("", "", {})),
        walk_fn=lambda *a, **k: {},
        export_state_fn=lambda _h: "{}",
        say=logs.append,
        cancel_requested=None,
        email_otp_provider=email_otp_provider,
        avoid_totp_steps=None,
        http=http,
        ua="Mozilla/5.0",
        accept_lang="en-US",
        oai_lang="en-US",
    )
    return ctx, logs


class TestLoginFallbacks(unittest.TestCase):
    def test_password_invalid_falls_back_to_email_otp_when_provider_available(self) -> None:
        for code in ("invalid_username_or_password", "password_reset_required"):
            http = _FakeHttp(401, {"error": {"code": code, "message": "rejected"}})
            ctx, logs = _make_ctx(http, email_otp_provider=lambda _ts: "123456")
            kind, url, _pv, _ts, need_send = _submit_email_and_password_steps(
                ctx,
                "https://auth.openai.com/email-verification",
                200,
            )
            self.assertEqual(kind, "email_otp_verification")
            self.assertIn("/email-verification", url)
            self.assertTrue(need_send)
            self.assertTrue(any("自动回退邮箱 OTP 登录" in m for m in logs))

    def test_password_invalid_still_raises_without_email_otp_provider(self) -> None:
        http = _FakeHttp(401, {"error": {"code": "invalid_username_or_password"}})
        ctx, _logs = _make_ctx(http, email_otp_provider=None)
        with self.assertRaises(ProtocolLoginError) as cm:
            _submit_email_and_password_steps(ctx, "https://auth.openai.com/email-verification", 200)
        self.assertIn("invalid_username_or_password", str(cm.exception))

    def test_post_email_otp_mfa_without_totp_raises_clear_error(self) -> None:
        http = _FakeHttp(200, {})
        ctx, _logs = _make_ctx(
            http,
            password="",
            totp_secret="",
            email_otp_provider=lambda _ts: "661303",
            complete_email_otp_fn=lambda *a, **k: (
                "mfa_challenge",
                "https://auth.openai.com/mfa-challenge/abc123",
                {"page": {"type": "mfa_challenge"}},
            ),
        )
        with self.assertRaises(ProtocolLoginError) as cm:
            _complete_login_post_password_challenges(
                ctx,
                kind="email_otp_verification",
                url="https://auth.openai.com/email-verification",
                pv_data={},
                otp_min_ts=1700000000.0,
                need_email_otp_send=True,
            )
        self.assertIn("未保存 TOTP 密钥", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
