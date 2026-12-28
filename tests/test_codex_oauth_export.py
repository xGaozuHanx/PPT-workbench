"""Unit and API tests for standard Codex CLI OAuth auth.json export & codex_agent error handling."""
from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from adapters import codex_agent
from core.app_models import MailAccount
from workbench.api.app import create_app
from workbench.api.context import WorkbenchRuntime
from workbench.protocol.codex_service import (
    build_codex_oauth_auth_json,
    generate_codex_oauth_auth_for_account,
)
from workbench.protocol.rt_auth import RtRefreshError


def _make_fake_jwt(claims: dict) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{header}.{payload}.sig"


class CodexAgentErrorParsingTests(unittest.TestCase):
    def test_register_agent_surfaces_agent_registry_not_enabled_error(self) -> None:
        err_payload = base64.urlsafe_b64encode(
            json.dumps({"errorCode": "agent_registry_not_enabled", "kind": "AuthApiFailure"}).encode()
        ).decode()
        fake_resp = SimpleNamespace(
            status_code=200,
            url=f"https://auth.openai.com/error?payload={err_payload}",
            headers={"content-type": "text/html; charset=utf-8"},
            text="<!DOCTYPE html><html><body>Error</body></html>",
            json=lambda: (_ for _ in ()).throw(ValueError("Expecting value: line 1 column 1 (char 0)")),
        )
        with patch.object(codex_agent.requests, "post", return_value=fake_resp):
            with self.assertRaises(RuntimeError) as ctx:
                codex_agent.register_agent("fake-at", "ssh-ed25519 AAAA")
        self.assertIn("agent_registry_not_enabled", str(ctx.exception))
        self.assertNotIn("Expecting value", str(ctx.exception))


class CodexOAuthAuthBuilderTests(unittest.TestCase):
    def test_build_standard_codex_oauth_auth_json(self) -> None:
        at = _make_fake_jwt(
            {
                "exp": 1999999999,
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "acct-team-123",
                    "chatgpt_plan_type": "team",
                },
            }
        )
        idt = _make_fake_jwt({"email": "u@example.com"})
        obj = build_codex_oauth_auth_json(
            access_token=at,
            refresh_token="rt_sample_123",
            id_token=idt,
            last_refresh="2026-12-26T00:10:00Z",
        )
        self.assertEqual(obj["auth_mode"], "chatgpt")
        self.assertIsNone(obj["OPENAI_API_KEY"])
        self.assertEqual(obj["tokens"]["id_token"], idt)
        self.assertEqual(obj["tokens"]["access_token"], at)
        self.assertEqual(obj["tokens"]["refresh_token"], "rt_sample_123")
        self.assertEqual(obj["tokens"]["account_id"], "acct-team-123")
        self.assertEqual(obj["last_refresh"], "2026-12-26T00:10:00Z")

    def test_generate_oauth_prefers_rt_refresh_and_falls_back_to_pkce_on_invalid_grant(self) -> None:
        at = _make_fake_jwt(
            {
                "exp": 1999999999,
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "acct-pkce-999",
                    "chatgpt_plan_type": "team",
                },
            }
        )
        acct = MailAccount(
            email="demo@icloud.com",
            password="",
            client_id="",
            refresh_token="",
            raw="demo@icloud.com",
            openai_rt="rt_stale_old",
        )
        with (
            patch(
                "workbench.protocol.codex_service.refresh_access_token_via_rt",
                side_effect=RtRefreshError("invalid_grant", invalid_grant=True),
            ) as mock_refresh,
            patch(
                "workbench.protocol.codex_service.authorize_rt_via_protocol",
                return_value={
                    "refresh_token": "rt_fresh_new",
                    "oauth_access_token": at,
                    "id_token": "idt_fresh",
                    "workspace_id": "acct-pkce-999",
                    "workspace_name": "MyTeam",
                    "storage_state_json": "{}",
                    "refreshed_session": {},
                },
            ) as mock_pkce,
        ):
            res = generate_codex_oauth_auth_for_account(acct, {})

        mock_refresh.assert_called_once()
        mock_pkce.assert_called_once()
        self.assertEqual(res["auth_mode"], "chatgpt")
        self.assertEqual(res["account_id"], "acct-pkce-999")
        self.assertEqual(res["plan_type"], "team")
        self.assertEqual(res["auth"]["tokens"]["refresh_token"], "rt_fresh_new")
        self.assertEqual(res["auth"]["tokens"]["id_token"], "idt_fresh")
        self.assertEqual(res["_persist"]["refresh_token"], "rt_fresh_new")

    def test_generate_oauth_accepts_new_rt_dot_prefix_for_fast_refresh(self) -> None:
        at = _make_fake_jwt(
            {
                "exp": 1999999999,
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "acct-rt-dot-1",
                    "chatgpt_plan_type": "self_serve_business_prolite",
                },
            }
        )
        acct = MailAccount(
            email="dot@icloud.com",
            password="",
            client_id="",
            refresh_token="",
            raw="dot@icloud.com",
            openai_rt="rt.1_existing_token",
        )
        with patch(
            "workbench.protocol.codex_service.refresh_access_token_via_rt",
            return_value={
                "access_token": at,
                "refresh_token": "rt.1_rotated_token",
                "id_token": "idt_dot",
                "token_exp": 1999999999,
            },
        ) as mock_refresh:
            res = generate_codex_oauth_auth_for_account(acct, {})
        mock_refresh.assert_called_once()
        self.assertEqual(res["rt_source"], "rt_refresh")
        self.assertEqual(res["auth"]["tokens"]["refresh_token"], "rt.1_rotated_token")
        self.assertEqual(res["account_id"], "acct-rt-dot-1")


class CodexOAuthApiRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="codex_oauth_api_")
        self.db_path = Path(self._tmp.name) / "workbench.db"
        self.rt = WorkbenchRuntime(db_path=self.db_path)
        self.app = create_app(runtime=self.rt)
        self.client = TestClient(self.app)
        self.rt.accounts.upsert_account(
            MailAccount(
                email="alice@icloud.com",
                password="",
                client_id="",
                refresh_token="",
                raw="alice@icloud.com",
                account_type="team",
                openai_rt="rt_initial",
            )
        )
        self.rt.accounts.upsert_session("alice@icloud.com", {"access_token": "web_at"})

    def tearDown(self) -> None:
        self.client.close()
        self.rt.close()
        self._tmp.cleanup()

    def test_single_and_batch_oauth_export_persists_rotated_rt(self) -> None:
        fresh_at = _make_fake_jwt(
            {
                "exp": 1999999999,
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "ws-team-42",
                    "chatgpt_plan_type": "team",
                },
            }
        )
        fake_auth = build_codex_oauth_auth_json(
            access_token=fresh_at,
            refresh_token="rt_rotated_99",
            id_token="idt_99",
            account_id="ws-team-42",
        )

        def _fake_gen(account, session, **_kw):
            return {
                "email": account.email,
                "filename": "alice_icloud.com_auth.json",
                "content": json.dumps(fake_auth, indent=2) + "\n",
                "auth": fake_auth,
                "auth_mode": "chatgpt",
                "account_id": "ws-team-42",
                "plan_type": "team",
                "workspace_name": "MyTeam",
                "agent_runtime_id": "",
                "rt_source": "rt_refresh",
                "_persist": {
                    "refresh_token": "rt_rotated_99",
                    "access_token": fresh_at,
                    "id_token": "idt_99",
                    "token_exp": 1999999999,
                    "storage_state_json": "",
                    "refreshed_session": {},
                },
            }

        with patch("workbench.api.routes_accounts.generate_codex_oauth_auth_for_account", side_effect=_fake_gen):
            r = self.client.post("/api/accounts/alice@icloud.com/codex-auth", json={})
            self.assertEqual(r.status_code, 200, r.text)
            body = r.json()
            self.assertEqual(body["auth_mode"], "chatgpt")
            self.assertEqual(body["account_id"], "ws-team-42")
            self.assertEqual(body["auth"]["tokens"]["refresh_token"], "rt_rotated_99")
            self.assertNotIn("_persist", body)

            # Verify rotated RT persisted back to DB
            updated = self.rt.accounts.get_account("alice@icloud.com")
            self.assertEqual(updated.openai_rt, "rt_rotated_99")
            sess = self.rt.accounts.get_session("alice@icloud.com") or {}
            self.assertEqual(sess.get("id_token"), "idt_99")

            # Verify batch ZIP endpoint
            rz = self.client.post("/api/accounts/export-codex-zip", json={"emails": ["alice@icloud.com"]})
            self.assertEqual(rz.status_code, 200, rz.text)
            self.assertEqual(rz.headers.get("X-Codex-Succeeded"), "1")
            with zipfile.ZipFile(io.BytesIO(rz.content)) as zf:
                self.assertIn("alice_icloud.com_auth.json", zf.namelist())
                self.assertIn("_summary.txt", zf.namelist())
                exported = json.loads(zf.read("alice_icloud.com_auth.json").decode("utf-8"))
                self.assertEqual(exported["auth_mode"], "chatgpt")
                self.assertEqual(exported["tokens"]["account_id"], "ws-team-42")


if __name__ == "__main__":
    unittest.main()
