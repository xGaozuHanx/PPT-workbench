"""Unit tests for modular pipeline nodes: rotate_mfa, logout_devices, phone_verify, and TaskEngine pipeline."""
from __future__ import annotations

import base64
import json
import os
import tempfile
import time
import unittest

from core.app_models import MailAccount
from engines.protocol_login_core.protocol_mfa import enable_totp_mfa_via_protocol
from workbench.api import WorkbenchRuntime, create_app
from workbench.jobs import PIPELINE_ALLOWED_STEPS, PIPELINE_NODE_CATALOG
from workbench.protocol.security import logout_devices_via_protocol, verify_phone_via_protocol


def _acct(email: str, **kw) -> MailAccount:
    defaults = {"password": "", "client_id": "", "refresh_token": "", "raw": email}
    defaults.update(kw)
    return MailAccount(email=email, **defaults)


def _fake_jwt(exp: int | None = None) -> str:
    payload = {
        "exp": exp or int(time.time()) + 3600,
        "https://api.openai.com/auth": {"chatgpt_plan_type": "free"},
    }
    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode().rstrip("=")
    return f"{b64({'alg': 'RS256'})}.{b64(payload)}.sig"


class _FakeCookies:
    def __init__(self):
        self.jar = []
        self._map = {}

    def set(self, name: str, value: str, domain: str = "", path: str = "/"):
        self._map[(domain, path, name)] = value


class _FakeResp:
    def __init__(self, status_code: int, payload: dict | None = None, *, headers: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text or (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _FakeHttp:
    def __init__(self, handler):
        self._handler = handler
        self.cookies = _FakeCookies()
        self.headers = {"user-agent": "TestChrome/146"}
        self.calls: list[tuple[str, str, dict | None]] = []

    def get(self, url: str, **kwargs):
        self.calls.append(("GET", url, None))
        return self._handler("GET", url, None)

    def post(self, url: str, data=None, **kwargs):
        body = json.loads(data) if isinstance(data, str) and data.strip().startswith("{") else data
        self.calls.append(("POST", url, body))
        return self._handler("POST", url, body)

    def close(self):
        pass


class _FakePhoneProvider:
    def __init__(self, numbers: list[str], codes: list[str | None]):
        self.numbers = list(numbers)
        self.codes = list(codes)
        self.got = 0
        self.cancelled = 0
        self.finished = 0

    def get_phone_number(self, country=None):
        if self.got >= len(self.numbers):
            return None
        num = self.numbers[self.got]
        self.got += 1
        return num

    def get_verification_code(self, timeout: int = 90):
        idx = self.got - 1
        return self.codes[idx] if 0 <= idx < len(self.codes) else None

    def cancel(self):
        self.cancelled += 1
        return True

    def finish(self):
        self.finished += 1
        return True


class PipelineNodesTests(unittest.TestCase):
    def test_mfa_force_rotate_replaces_existing_factor(self):
        secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
        seen_paths: list[str] = []

        def handler(method, url, body):
            seen_paths.append(f"{method} {url}")
            if url.endswith("/backend-api/accounts/mfa_info"):
                return _FakeResp(200, {"mfa_enabled": True, "factors": {"totp": [{"id": "old-factor"}]}})
            if url.endswith("/backend-api/accounts/mfa/enroll"):
                return _FakeResp(200, {"secret": secret, "session_id": "sess-rot-1"})
            if url.endswith("/backend-api/accounts/mfa/user/activate_enrollment"):
                return _FakeResp(200, {"success": True, "authenticator": "enabled", "recovery_codes": ["RC-1"]})
            return _FakeResp(404, {"detail": "not found"})

        fake_http = _FakeHttp(handler)
        acct = _acct("rot@example.test", openai_password="Password123456!")
        res = enable_totp_mfa_via_protocol(
            account=acct,
            access_token=_fake_jwt(),
            force_rotate=True,
            refresh_session_after_enable=False,
            allow_protocol_relogin=False,
            session_factory=lambda *a, **kw: fake_http,
        )
        self.assertEqual(res["mfa_status"], "rotated")
        self.assertEqual(res["totp_secret"], secret)
        self.assertTrue(any("/mfa/enroll" in p for p in seen_paths))
        self.assertTrue(any("/activate_enrollment" in p for p in seen_paths))

    def test_logout_devices_others_mode_revokes_only_remote_and_trusted(self):
        revoked_sessions: list[str] = []
        revoked_trusted: list[str] = []

        def handler(method, url, body):
            if "/backend-api/accounts/sessions?include_trusted_devices=true" in url:
                return _FakeResp(200, {
                    "devices": [
                        {"session_id": "us_cur", "is_current_device": True, "is_trusted_device": False},
                        {"session_id": "us_rem1", "is_current_device": False, "is_trusted_device": False, "display_name": "Phone"},
                        {"session_id": "us_rem2", "is_current_device": False, "is_trusted_device": True, "hashed_device_id": "hash_2", "display_name": "Laptop"},
                    ]
                })
            if url.endswith("/backend-api/accounts/sessions/revoke"):
                revoked_sessions.append(body["session_id"])
                return _FakeResp(200, {"ok": True})
            if url.endswith("/backend-api/accounts/trusted_devices/revoke"):
                revoked_trusted.append(body["device_id_hash"])
                return _FakeResp(200, {"ok": True})
            return _FakeResp(404, {})

        fake_http = _FakeHttp(handler)
        res = logout_devices_via_protocol(
            account=_acct("sec@example.test"),
            access_token=_fake_jwt(),
            mode="others",
            allow_protocol_relogin=False,
            session_factory=lambda *a, **kw: fake_http,
        )
        self.assertEqual(revoked_sessions, ["us_rem1", "us_rem2"])
        self.assertEqual(revoked_trusted, ["hash_2"])
        self.assertEqual(res["revoked_sessions"], 2)
        self.assertEqual(res["revoked_trusted"], 1)

    def test_logout_devices_all_mode_calls_logout_all(self):
        called = []

        def handler(method, url, body):
            called.append(f"{method} {url}")
            if url.endswith("/backend-api/accounts/logout_all"):
                return _FakeResp(200, {"ok": True})
            return _FakeResp(404, {})

        fake_http = _FakeHttp(handler)
        res = logout_devices_via_protocol(
            account=_acct("sec2@example.test"),
            access_token=_fake_jwt(),
            mode="all",
            relogin_after=False,
            allow_protocol_relogin=False,
            session_factory=lambda *a, **kw: fake_http,
        )
        self.assertEqual(res["mode"], "all")
        self.assertFalse(res["relogged_in"])
        self.assertTrue(any("/accounts/logout_all" in c for c in called))

    def test_phone_verify_skips_sms_when_already_verified(self):
        def handler(method, url, body):
            if url.endswith("/codex/device"):
                return _FakeResp(302, headers={"Location": "https://auth.openai.com/workspace"})
            if url.endswith("/workspace"):
                return _FakeResp(200, text="<html>workspace</html>")
            return _FakeResp(404, {})

        provider = _FakePhoneProvider(["+12025550101"], ["123456"])
        res = verify_phone_via_protocol(
            account=_acct("ph1@example.test"),
            storage_state_json=json.dumps({"cookies": [{"name": "oai-did", "value": "d1", "domain": ".openai.com"}]}),
            phone_provider=provider,
            allow_protocol_relogin=False,
            session_factory=lambda *a, **kw: _FakeHttp(handler),
        )
        self.assertEqual(res["phone_status"], "already_verified")
        self.assertEqual(provider.got, 0)

    def test_phone_verify_retries_failed_number_and_confirms_second(self):
        send_count = {"n": 0}

        def handler(method, url, body):
            if url.endswith("/codex/device"):
                return _FakeResp(302, headers={"Location": "https://auth.openai.com/add-phone"})
            if url.endswith("/add-phone"):
                return _FakeResp(200, text="<html>add-phone</html>")
            if url.endswith("/api/accounts/add-phone/send"):
                send_count["n"] += 1
                if send_count["n"] == 1:
                    return _FakeResp(400, {"error": {"code": "unsupported_phone", "message": "bad number"}})
                return _FakeResp(200, {"continue_url": "https://auth.openai.com/phone-verification"})
            if url.endswith("/api/accounts/phone-otp/validate"):
                self.assertEqual(body["code"], "654321")
                return _FakeResp(200, {"continue_url": "https://auth.openai.com/workspace"})
            return _FakeResp(404, {})

        provider = _FakePhoneProvider(["+12025550101", "+12025550102"], ["111111", "654321"])
        res = verify_phone_via_protocol(
            account=_acct("ph2@example.test"),
            storage_state_json=json.dumps({"cookies": [{"name": "oai-did", "value": "d2", "domain": ".openai.com"}]}),
            phone_provider=provider,
            max_attempts=3,
            allow_protocol_relogin=False,
            session_factory=lambda *a, **kw: _FakeHttp(handler),
        )
        self.assertEqual(res["phone_status"], "verified")
        self.assertEqual(res["phone_number"], "+12025550102")
        self.assertEqual(provider.got, 2)
        self.assertEqual(provider.cancelled, 1)
        self.assertEqual(provider.finished, 1)

    def test_pipeline_engine_respects_enabled_toggle_order_and_serial_abort(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = WorkbenchRuntime(db_path=os.path.join(tmp, "test.db"), auto_migrate_legacy=False)
            try:
                repo = runtime.accounts
                repo.upsert_account(_acct("pipe@example.test", group="初始"))
                engine = runtime.engine

                trace: list[tuple[str, dict]] = []
                engine.register_handler("protocol_login", lambda a, s, c, ev, log: (trace.append(("login", dict(c))), {"message": "登录OK"})[1])
                engine.register_handler("rotate_mfa", lambda a, s, c, ev, log: (trace.append(("rotate_mfa", dict(c))), {"message": "换绑OK"})[1])
                engine.register_handler("logout_devices", lambda a, s, c, ev, log: (trace.append(("logout", dict(c))), {"message": "踢出OK"})[1])

                # 1) Disabled node skipped, enabled nodes run in exact order with per-step config + real set_group
                rec = engine.submit_task(
                    "pipeline",
                    ["pipe@example.test"],
                    config={
                        "steps": [
                            {"id": "protocol_login", "enabled": True, "config": {"allow_cookie_refresh": False}},
                            {"id": "rotate_mfa", "enabled": False, "config": {}},
                            {"id": "logout_devices", "enabled": True, "config": {"mode": "all"}},
                            {"id": "set_group", "enabled": True, "config": {"group": "已接管"}},
                        ]
                    },
                )
                self.assertTrue(engine.wait_for_task_completion(rec["task_id"], timeout=5.0))

                detail = engine.tasks.get_task_detail(rec["task_id"])
                self.assertEqual(detail["succeeded"], 1)
                self.assertEqual([t[0] for t in trace], ["login", "logout"])
                self.assertFalse(trace[0][1]["allow_cookie_refresh"])
                self.assertEqual(trace[1][1]["mode"], "all")
                updated = repo.get_account("pipe@example.test")
                self.assertEqual(updated.group, "已接管")

                # 2) Strict serial abort when a step fails
                trace.clear()
                def fail_login(a, s, c, ev, log):
                    trace.append(("login_fail", {}))
                    raise RuntimeError("密码错误")

                engine.register_handler("protocol_login", fail_login)
                rec2 = engine.submit_task(
                    "pipeline",
                    ["pipe@example.test"],
                    config={
                        "steps": [
                            {"id": "protocol_login", "enabled": True},
                            {"id": "logout_devices", "enabled": True},
                        ]
                    },
                )
                self.assertTrue(engine.wait_for_task_completion(rec2["task_id"], timeout=5.0))

                detail2 = engine.tasks.get_task_detail(rec2["task_id"])
                self.assertEqual(detail2["failed"], 1)
                self.assertEqual([t[0] for t in trace], ["login_fail"])
                self.assertIn("密码错误", detail2["items"][0]["message"])
            finally:
                runtime.close()

    def test_pipeline_catalog_api_endpoint(self):
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as tmp:
            runtime = WorkbenchRuntime(db_path=os.path.join(tmp, "api.db"), auto_migrate_legacy=False)
            app = create_app(runtime, web_dist_dir=os.path.join(tmp, "no_dist"))
            client = TestClient(app)
            try:
                resp = client.get("/api/pipeline/catalog")
                self.assertEqual(resp.status_code, 200)
                data = resp.json()
                node_ids = {n["id"] for n in data["nodes"]}
                self.assertTrue({"register", "protocol_login", "protocol_mfa", "rotate_mfa", "phone_verify", "logout_devices", "liveness"}.issubset(node_ids))
                self.assertGreaterEqual(len(data["default_presets"]), 4)
            finally:
                client.close()
                runtime.close()

    def test_catalog_nodes_are_all_in_allowed_steps(self):
        for node in PIPELINE_NODE_CATALOG:
            self.assertIn(node["id"], PIPELINE_ALLOWED_STEPS)


if __name__ == "__main__":
    unittest.main()
