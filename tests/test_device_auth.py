"""Unit and API tests for external device code authorization (Scenario A)."""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs

from fastapi.testclient import TestClient

from core.app_models import MailAccount
from workbench.api import WorkbenchRuntime, create_app
from workbench.protocol.device_auth import (
    DeviceAuthError,
    DeviceAuthNeedsBrowserError,
    authorize_device_code_via_protocol,
    detect_device_client,
    format_deviceauth_error,
    normalize_device_user_code,
)


class _FakeJarItem:
    def __init__(self, name: str, value: str, domain: str = ".auth.openai.com", path: str = "/") -> None:
        self.name = name
        self.value = value
        self.domain = domain
        self.path = path


class _FakeCookieJar:
    def __init__(self) -> None:
        self.jar: list[_FakeJarItem] = []

    def set(self, name: str, value: str, domain: str = ".auth.openai.com", path: str = "/") -> None:
        for item in self.jar:
            if item.name == name and item.domain == domain and item.path == path:
                item.value = value
                return
        self.jar.append(_FakeJarItem(name, value, domain, path))

    def get(self, name: str, default: str = "") -> str:
        for item in reversed(self.jar):
            if item.name == name:
                return item.value
        return default


class _FakeResp:
    def __init__(self, status_code: int, text: str = "", headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = dict(headers or {})

    def json(self):
        return json.loads(self.text) if self.text else {}


def _encode_client_auth_session(payload: dict) -> str:
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii").rstrip("=")
    return f"{raw}.sig"


class _FakeDeviceHttp:
    """Deterministic fake HTTP session modelling OpenAI's /codex/device redirect & consent chain."""

    def __init__(
        self,
        *,
        codex_enabled: bool | None = True,
        authorize_code_status: int = 200,
        authorize_code_body: dict | None = None,
        enable_setting_status: int = 200,
        reject_workspace_until_enabled: bool = False,
    ) -> None:
        self.headers = {"user-agent": "Mozilla/5.0 Chrome/146.0.0.0"}
        self.cookies = _FakeCookieJar()
        self.codex_enabled = codex_enabled
        self.authorize_code_status = authorize_code_status
        self.authorize_code_body = authorize_code_body or {}
        self.enable_setting_status = enable_setting_status
        self.reject_workspace_until_enabled = reject_workspace_until_enabled
        self.calls: list[tuple[str, str, str]] = []
        self.authorize_posts: list[dict[str, list[str]]] = []

    def get(self, url: str, **_kwargs):
        self.calls.append(("GET", url, ""))
        if url.endswith("/codex/device"):
            return _FakeResp(302, headers={"Location": "https://auth.openai.com/api/accounts/deviceauth/authorize"})
        if url.endswith("/api/accounts/deviceauth/authorize"):
            self.cookies.set("oai-device-auth", "dev-state-cookie", domain="auth.openai.com")
            return _FakeResp(
                307,
                headers={
                    "Location": (
                        "https://auth.openai.com/oauth/authorize?"
                        "response_type=code&client_id=app_EMoamEEZ73f0CkXaXp7hrann"
                        "&redirect_uri=https%3A%2F%2Fauth.openai.com%2Fdeviceauth%2Fcallback"
                        "&state=deviceauth-v2.state123"
                    )
                },
            )
        if "/oauth/authorize" in url:
            beta = {} if self.codex_enabled is None else {"codex_device_code_auth": self.codex_enabled}
            ws_cookie = _encode_client_auth_session(
                {
                    "workspaces": [
                        {
                            "id": "ws-personal-1",
                            "kind": "personal",
                            "beta_settings": beta,
                        }
                    ]
                }
            )
            self.cookies.set("oai-client-auth-session", ws_cookie, domain="auth.openai.com")
            return _FakeResp(302, headers={"Location": "https://auth.openai.com/sign-in-with-chatgpt/codex/consent"})
        if url.endswith("/sign-in-with-chatgpt/codex/consent"):
            return _FakeResp(200, text="<html>Sign in to Codex</html>")
        if "/deviceauth/callback" in url:
            return _FakeResp(200, text="<html>Enter 9-character code</html>")
        return _FakeResp(404, text="not found")

    def post(self, url: str, data: str = "", **_kwargs):
        self.calls.append(("POST", url, str(data or "")))
        if url.endswith("/api/accounts/workspace/select"):
            if self.reject_workspace_until_enabled and self.codex_enabled is not True:
                return _FakeResp(401, text=json.dumps({"error": {"code": "deviceauth_disabled"}}))
            return _FakeResp(
                200,
                text=json.dumps(
                    {
                        "continue_url": (
                            "https://auth.openai.com/deviceauth/callback"
                            "?code=auth_code_xyz&state=deviceauth-v2.state123"
                        )
                    }
                ),
            )
        if url.endswith("/api/accounts/deviceauth/authorize_code"):
            self.authorize_posts.append(parse_qs(str(data or "")))
            return _FakeResp(self.authorize_code_status, text=json.dumps(self.authorize_code_body))
        return _FakeResp(404, text="{}")

    def patch(self, url: str, **_kwargs):
        self.calls.append(("PATCH", url, ""))
        if "/backend-api/settings/account_user_setting" in url and "feature=enable_device_code_auth" in url:
            if 200 <= self.enable_setting_status < 300:
                self.codex_enabled = True
                return _FakeResp(self.enable_setting_status, text=json.dumps({"enable_device_code_auth": True}))
            return _FakeResp(self.enable_setting_status, text="{}")
        return _FakeResp(404, text="{}")

    def close(self) -> None:
        pass


def _storage_with_auth_cookie() -> str:
    return json.dumps(
        {
            "cookies": [
                {"name": "__Host-usc_abc", "value": "sess-1", "domain": "auth.openai.com", "path": "/"},
                {"name": "oai-did", "value": "did-123", "domain": ".openai.com", "path": "/"},
            ]
        }
    )


class DeviceCodeAuthUnitTests(unittest.TestCase):
    def test_normalize_device_user_code_variants(self):
        self.assertEqual(normalize_device_user_code("abcd-efgh9"), ("ABCD-EFGH9", "ABCDEFGH9"))
        self.assertEqual(normalize_device_user_code("  a1b2c3d4e  "), ("A1B2-C3D4E", "A1B2C3D4E"))
        self.assertEqual(normalize_device_user_code("WXYZ 1234"), ("WXYZ-1234", "WXYZ1234"))
        cli_output = (
            "1. Open this link in your browser:\n"
            "   https://auth.openai.com/codex/device\n"
            "2. Enter this one-time code:\n"
            "   K9P2-M7Q4X\n"
        )
        self.assertEqual(normalize_device_user_code(cli_output), ("K9P2-M7Q4X", "K9P2M7Q4X"))
        with self.assertRaises(ValueError):
            normalize_device_user_code("short")
        with self.assertRaises(ValueError):
            normalize_device_user_code("")

    def test_detect_device_client(self):
        self.assertEqual(detect_device_client("ABCD-EFGH9"), "codex")
        self.assertEqual(detect_device_client("https://auth.openai.com/basispoints/device ABCD-EFGH9"), "basispoints")
        self.assertEqual(detect_device_client("ABCD-EFGH9", "office"), "basispoints")

    def test_format_deviceauth_error_mapping(self):
        msg, needs_b = format_deviceauth_error(400, {"error": {"code": "deviceauth_user_code_expired"}})
        self.assertIn("已过期", msg)
        self.assertFalse(needs_b)

        msg2, needs_b2 = format_deviceauth_error(403, {"error": {"code": "sentinel_required"}})
        self.assertTrue(needs_b2)
        self.assertIn("安全校验", msg2)

    def test_protocol_device_auth_happy_path_submits_exact_form_fields(self):
        fake_http = _FakeDeviceHttp(codex_enabled=True, authorize_code_status=200)
        account = MailAccount("dev@icloud.com", "", "", "", "", group="iCloud")
        session = {"access_token": "at-1", "storage_state_json": _storage_with_auth_cookie()}

        res = authorize_device_code_via_protocol(
            account,
            session,
            user_code="ab12-cd345",
            session_factory=lambda *_a, **_kw: fake_http,
        )
        self.assertEqual(res["status"], "authorized")
        self.assertEqual(res["mode"], "protocol")
        self.assertEqual(res["user_code"], "AB12-CD345")
        self.assertEqual(len(fake_http.authorize_posts), 1)
        posted = fake_http.authorize_posts[0]
        self.assertEqual(posted["user_code"], ["AB12-CD345"])
        self.assertEqual(posted["user_code_text"], ["AB12CD345"])
        self.assertEqual(posted["device_code"], ["AB12CD345"])
        self.assertEqual(posted["decision"], ["grant"])
        self.assertEqual(posted["authorization_code"], ["auth_code_xyz"])
        self.assertEqual(posted["state"], ["deviceauth-v2.state123"])
        self.assertEqual([posted[f"character_{i}"][0] for i in range(1, 10)], list("AB12CD345"))

    def test_protocol_device_auth_auto_enables_codex_setting_when_disabled(self):
        fake_http = _FakeDeviceHttp(codex_enabled=False, authorize_code_status=200, enable_setting_status=200)
        account = MailAccount("dev2@icloud.com", "", "", "", "", group="iCloud")
        session = {"access_token": "at-valid", "storage_state_json": _storage_with_auth_cookie()}

        res = authorize_device_code_via_protocol(
            account,
            session,
            user_code="ZX98-CV765",
            session_factory=lambda *_a, **_kw: fake_http,
        )
        self.assertEqual(res["status"], "authorized")
        self.assertTrue(
            any(
                m == "PATCH"
                and "/backend-api/settings/account_user_setting" in u
                and "feature=enable_device_code_auth" in u
                for m, u, _ in fake_http.calls
            )
        )

    def test_protocol_device_auth_auto_enables_when_unset_or_401_deviceauth_disabled(self):
        # Case 1: beta_settings omits enable_device_code_auth (None -> default off)
        fake_unset = _FakeDeviceHttp(
            codex_enabled=None,
            authorize_code_status=200,
            enable_setting_status=200,
            reject_workspace_until_enabled=True,
        )
        account = MailAccount("dev_unset@icloud.com", "", "", "", "", group="iCloud")
        session = {"access_token": "at-valid", "storage_state_json": _storage_with_auth_cookie()}
        res = authorize_device_code_via_protocol(
            account,
            session,
            user_code="4HXV-WF3VF",
            session_factory=lambda *_a, **_kw: fake_unset,
        )
        self.assertEqual(res["status"], "authorized")
        self.assertTrue(
            any(
                m == "PATCH"
                and "/backend-api/settings/account_user_setting" in u
                and "feature=enable_device_code_auth" in u
                for m, u, _ in fake_unset.calls
            )
        )

        # Case 2: server returns 401 deviceauth_disabled directly on workspace/select -> catches, enables, retries
        fake_401 = _FakeDeviceHttp(
            codex_enabled=True,
            authorize_code_status=200,
            enable_setting_status=200,
            reject_workspace_until_enabled=True,
        )
        ws_calls = {"n": 0}
        orig_post = fake_401.post

        def _post_with_first_401(url: str, data: str = "", **kw):
            if url.endswith("/api/accounts/workspace/select"):
                ws_calls["n"] += 1
                if ws_calls["n"] == 1:
                    return _FakeResp(401, text=json.dumps({"error": {"code": "deviceauth_disabled"}}))
            return orig_post(url, data=data, **kw)

        fake_401.post = _post_with_first_401  # type: ignore[method-assign]
        res2 = authorize_device_code_via_protocol(
            account,
            session,
            user_code="4HXV-WF3VF",
            session_factory=lambda *_a, **_kw: fake_401,
        )
        self.assertEqual(res2["status"], "authorized")
        self.assertEqual(ws_calls["n"], 2)
        self.assertTrue(
            any(
                m == "PATCH"
                and "/backend-api/settings/account_user_setting" in u
                and "feature=enable_device_code_auth" in u
                for m, u, _ in fake_401.calls
            )
        )

    def test_protocol_device_auth_raises_needs_browser_on_403_sentinel(self):
        fake_http = _FakeDeviceHttp(
            codex_enabled=True,
            authorize_code_status=403,
            authorize_code_body={"error": {"code": "sentinel_blocked", "message": "sentinel check failed"}},
        )
        account = MailAccount("dev3@icloud.com", "", "", "", "", group="iCloud")
        session = {"access_token": "at-valid", "storage_state_json": _storage_with_auth_cookie()}

        with self.assertRaises(DeviceAuthNeedsBrowserError):
            authorize_device_code_via_protocol(
                account,
                session,
                user_code="AB12-CD345",
                session_factory=lambda *_a, **_kw: fake_http,
            )

    def test_protocol_device_auth_raises_terminal_error_on_expired_code(self):
        fake_http = _FakeDeviceHttp(
            codex_enabled=True,
            authorize_code_status=400,
            authorize_code_body={"error": {"code": "deviceauth_user_code_expired"}},
        )
        account = MailAccount("dev4@icloud.com", "", "", "", "", group="iCloud")
        session = {"access_token": "at-valid", "storage_state_json": _storage_with_auth_cookie()}

        with self.assertRaises(DeviceAuthError) as ctx:
            authorize_device_code_via_protocol(
                account,
                session,
                user_code="AB12-CD345",
                session_factory=lambda *_a, **_kw: fake_http,
            )
        self.assertNotIsInstance(ctx.exception, DeviceAuthNeedsBrowserError)
        self.assertIn("已过期", str(ctx.exception))

    def test_protocol_device_auth_prefers_team_organization_workspace_over_free_personal(self):
        selected_ws: list[str] = []

        class _FakeTeamDeviceHttp(_FakeDeviceHttp):
            def get(self, url: str, **kw):
                if "/oauth/authorize" in url:
                    ws_cookie = _encode_client_auth_session(
                        {
                            "workspaces": [
                                {
                                    "id": "ws-personal-free",
                                    "name": None,
                                    "kind": "personal",
                                    "beta_settings": {"codex_device_code_auth": True},
                                },
                                {
                                    "id": "ws-team-myteam",
                                    "name": "MyTeam",
                                    "kind": "organization",
                                    "beta_settings": {"codex_device_code_auth": True},
                                },
                            ]
                        }
                    )
                    self.cookies.set("oai-client-auth-session", ws_cookie, domain="auth.openai.com")
                    return _FakeResp(302, headers={"Location": "https://auth.openai.com/sign-in-with-chatgpt/codex/consent"})
                return super().get(url, **kw)

            def post(self, url: str, data: str = "", **kw):
                if url.endswith("/api/accounts/workspace/select"):
                    selected_ws.append(json.loads(data).get("workspace_id", ""))
                return super().post(url, data=data, **kw)

        fake_http = _FakeTeamDeviceHttp(codex_enabled=True, authorize_code_status=200)
        account = MailAccount("team_dev@icloud.com", "", "", "", "", group="iCloud", account_type="team")
        session = {"access_token": "at-team", "storage_state_json": _storage_with_auth_cookie()}

        res = authorize_device_code_via_protocol(
            account,
            session,
            user_code="4ZFT-4758H",
            session_factory=lambda *_a, **_kw: fake_http,
        )
        self.assertEqual(res["status"], "authorized")
        self.assertEqual(selected_ws, ["ws-team-myteam"])
        self.assertEqual(res["workspace_id"], "ws-team-myteam")
        self.assertEqual(res["workspace_name"], "MyTeam")
        self.assertEqual(res["workspace_kind"], "organization")


class DeviceCodeAuthApiAndEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.rt = WorkbenchRuntime(
            db_path=self.root / "device_auth_test.db",
            auto_migrate_legacy=False,
        )
        self.app = create_app(self.rt, web_dist_dir=self.root / "no_dist")
        self.client = TestClient(self.app)
        self.rt.accounts.upsert_account(MailAccount("alice@icloud.com", "", "", "", "", group="iCloud", status="Session已获取"))
        self.rt.accounts.upsert_session(
            "alice@icloud.com",
            {"access_token": "at-alice", "storage_state_json": _storage_with_auth_cookie()},
        )

    def tearDown(self) -> None:
        self.client.close()
        self.rt.close()
        self._tmp.cleanup()

    def _wait_task(self, task_id: str, timeout: float = 5.0) -> dict:
        if not self.rt.engine.wait_for_task_completion(task_id, timeout=timeout):
            raise TimeoutError(f"Task {task_id} did not finish")
        r = self.client.get(f"/api/tasks/{task_id}")
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_api_device_auth_validates_and_falls_back_to_browser_on_sentinel(self):
        # Bad user code -> 400
        bad = self.client.post("/api/accounts/alice@icloud.com/device-auth", json={"user_code": "bad"})
        self.assertEqual(bad.status_code, 422)

        bad_fmt = self.client.post("/api/accounts/alice@icloud.com/device-auth", json={"user_code": "invalid-code-too-long-text"})
        self.assertEqual(bad_fmt.status_code, 400)

        # Missing account -> 404
        missing = self.client.post("/api/accounts/nobody@icloud.com/device-auth", json={"user_code": "AB12-CD345"})
        self.assertEqual(missing.status_code, 404)

        # Protocol raises DeviceAuthNeedsBrowserError -> engine seamlessly falls back to browser helper
        with patch(
            "workbench.jobs.engine.authorize_device_code_via_protocol",
            side_effect=DeviceAuthNeedsBrowserError("sentinel check", refreshed_session={"storage_state_json": _storage_with_auth_cookie()}),
        ), patch(
            "workbench.jobs.engine.run_browser_device_code_authorization",
            return_value={
                "status": "authorized",
                "mode": "browser",
                "user_code": "AB12-CD345",
                "client": "codex",
                "storage_state_json": _storage_with_auth_cookie(),
            },
        ) as mock_browser:
            resp = self.client.post(
                "/api/accounts/alice@icloud.com/device-auth",
                json={"user_code": "ab12cd345"},
            )
            self.assertEqual(resp.status_code, 200)
            task = self._wait_task(resp.json()["task_id"])
            self.assertEqual(task["status"], "completed")
            self.assertEqual(task["succeeded"], 1)
            self.assertEqual(task["failed"], 0)
            mock_browser.assert_called_once()
            detail = self.rt.accounts.get_account_detail("alice@icloud.com")
            self.assertIn("AB12-CD345", detail["last_activity"])


if __name__ == "__main__":
    unittest.main()
