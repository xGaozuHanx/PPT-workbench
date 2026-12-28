"""Unit tests for Block 1 backend features, repo_accounts split, and dead-code cleanup."""
from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.app_models import MailAccount
from adapters.token_checker import fetch_team_workspace_seat_stats, revoke_team_workspace_invites
from workbench.api import WorkbenchRuntime, create_app
from workbench.infra.account_importer import import_accounts_from_text
from workbench.jobs.catalog import (
    PIPELINE_ALLOWED_STEPS,
    PIPELINE_DEFAULT_PRESETS,
    PIPELINE_NODE_CATALOG,
)
from workbench.jobs.handlers.security import generate_strong_password
from workbench.storage import AccountsRepo, WorkbenchDB
from workbench.storage import repo_accounts, session_codec


def _make_jwt(user_id: str = "user-owner-1") -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(
        json.dumps(
            {
                "exp": 1999999999,
                "https://api.openai.com/auth": {"chatgpt_user_id": user_id, "chatgpt_plan_type": "team"},
            }
        ).encode()
    ).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class _FakeResp:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class ImportSecretProtectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.runtime = WorkbenchRuntime(db_path=self.root / "import_guard.db", auto_migrate_legacy=False)
        self.app = create_app(self.runtime, web_dist_dir=self.root / "no_dist")
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.runtime.close()
        self._tmp.cleanup()

    def test_upsert_accounts_bulk_protect_existing_secrets_vs_overwrite(self) -> None:
        repo = self.runtime.accounts
        repo.upsert_accounts_bulk(
            [
                MailAccount(
                    email="washed@example.com",
                    password="mailpw",
                    client_id="",
                    refresh_token="",
                    raw="washed@example.com",
                    group="已洗白",
                    openai_password="NewStrongPassword!99",
                    openai_mfa_enabled=True,
                    openai_mfa_method="authenticator",
                    openai_totp_secret="NEWSECRET2FA32CHARS",
                    openai_rt="rt_new_valid_token",
                ),
                MailAccount(
                    email="partial@example.com",
                    password="",
                    client_id="",
                    refresh_token="",
                    raw="partial@example.com",
                    group="未分组",
                    openai_password="KeepMyPassword!11",
                    openai_mfa_enabled=False,
                    openai_totp_secret="",
                    openai_rt="",
                ),
            ]
        )

        # Protect mode: existing non-empty secrets must NOT be overwritten, empty fields ARE filled,
        # and openai_mfa_enabled keeps MAX(existing, excluded).
        stats: dict[str, int] = {}
        repo.upsert_accounts_bulk(
            [
                MailAccount(
                    email="washed@example.com",
                    password="",
                    client_id="",
                    refresh_token="",
                    raw="washed@example.com----OldSellerPw----OLDSECRET",
                    group="老导出",
                    openai_password="OldSellerPassword!1",
                    openai_mfa_enabled=False,
                    openai_mfa_method="email",
                    openai_totp_secret="OLDSELLERSECRET",
                    openai_rt="rt_old_seller_token",
                ),
                MailAccount(
                    email="partial@example.com",
                    password="",
                    client_id="",
                    refresh_token="",
                    raw="partial@example.com",
                    group="未分组",
                    openai_password="KeepMyPassword!11",  # identical -> not counted as conflict overwrite
                    openai_mfa_enabled=True,
                    openai_totp_secret="FILL_EMPTY_TOTP",
                    openai_rt="rt_fill_empty",
                ),
                MailAccount(
                    email="fresh@example.com",
                    password="",
                    client_id="",
                    refresh_token="",
                    raw="fresh@example.com",
                    openai_password="FreshPassword!12",
                ),
            ],
            protect_existing_secrets=True,
            stats_out=stats,
        )

        self.assertEqual(stats["protected_secrets_count"], 1)
        self.assertEqual(repo.last_protected_secrets_count, 1)

        washed = repo.get_account("washed@example.com")
        self.assertIsNotNone(washed)
        self.assertEqual(washed.openai_password, "NewStrongPassword!99")
        self.assertEqual(washed.openai_totp_secret, "NEWSECRET2FA32CHARS")
        self.assertEqual(washed.openai_rt, "rt_new_valid_token")
        self.assertTrue(washed.openai_mfa_enabled)
        self.assertEqual(washed.openai_mfa_method, "authenticator")

        partial = repo.get_account("partial@example.com")
        self.assertIsNotNone(partial)
        self.assertEqual(partial.openai_password, "KeepMyPassword!11")
        self.assertEqual(partial.openai_totp_secret, "FILL_EMPTY_TOTP")
        self.assertEqual(partial.openai_rt, "rt_fill_empty")
        self.assertTrue(partial.openai_mfa_enabled)

        # Default (protect_existing_secrets=False): internal tasks can explicitly overwrite secrets
        repo.upsert_accounts_bulk(
            [
                MailAccount(
                    email="washed@example.com",
                    password="",
                    client_id="",
                    refresh_token="",
                    raw="",
                    openai_password="RotatedAgain!2026",
                    openai_totp_secret="ROTATED_SECRET_2",
                    openai_rt="rt_rotated_2",
                )
            ]
        )
        washed2 = repo.get_account("washed@example.com")
        self.assertEqual(washed2.openai_password, "RotatedAgain!2026")
        self.assertEqual(washed2.openai_totp_secret, "ROTATED_SECRET_2")
        self.assertEqual(washed2.openai_rt, "rt_rotated_2")

    def test_import_api_and_importer_default_protect_and_opt_out(self) -> None:
        # First import establishes washed secrets
        self.runtime.accounts.upsert_account(
            MailAccount(
                email="buyer@icloud.com",
                password="",
                client_id="",
                refresh_token="",
                raw="",
                group="已洗白",
                openai_password="WashedPassword!88",
                openai_mfa_enabled=True,
                openai_totp_secret="JBSWY3DPEHPK3PXP",
                openai_rt="rt_washed_current",
            )
        )

        # Re-importing old seller export line via API (protect_existing_secrets defaults to True)
        old_line = "buyer@icloud.com----OldSellerPw123!----OLDTOTPSECRET2345"
        r_protect = self.client.post("/api/accounts/import", json={"text": old_line})
        self.assertEqual(r_protect.status_code, 200)
        body = r_protect.json()
        self.assertEqual(body["imported_accounts"], 1)
        self.assertEqual(body["protected_secrets_count"], 1)

        acct = self.runtime.accounts.get_account("buyer@icloud.com")
        self.assertEqual(acct.openai_password, "WashedPassword!88")
        self.assertEqual(acct.openai_totp_secret, "JBSWY3DPEHPK3PXP")
        self.assertEqual(acct.openai_rt, "rt_washed_current")

        # Direct importer helper with protect_existing_secrets=False allows overwrite
        res_overwrite = import_accounts_from_text(
            self.runtime.accounts,
            old_line,
            protect_existing_secrets=False,
        )
        self.assertEqual(res_overwrite["protected_secrets_count"], 0)
        acct_after = self.runtime.accounts.get_account("buyer@icloud.com")
        self.assertEqual(acct_after.openai_password, "OldSellerPw123!")
        self.assertEqual(acct_after.openai_totp_secret, "OLDTOTPSECRET2345")


class TeamInviteRevocationTests(unittest.TestCase):
    def test_fetch_seat_stats_includes_pending_invites_detail(self) -> None:
        def fake_get(_sess, url: str, **_kw):
            if "/subscriptions?" in url:
                return _FakeResp(200, {"seats_in_use": 2, "seats_entitled": 5})
            if "/users?" in url:
                return _FakeResp(200, {"total": 2, "items": [{"email": "owner@example.com"}, {"email": "m1@example.com"}]})
            if "/invites?" in url:
                return _FakeResp(
                    200,
                    {
                        "total": 3,
                        "items": [
                            {"id": "inv-acc", "email_address": "m1@example.com", "status": 3, "created_time": "2026-01-01T00:00:00Z"},
                            {"id": "inv-p1", "email_address": "p1@example.com", "status": 2, "created_time": "2026-05-01T10:00:00Z"},
                            {"id": "inv-p2", "email_address": "p2@example.com", "status": 2, "created_time": "2026-05-02T11:30:00Z"},
                        ],
                    },
                )
            return _FakeResp(404, {})

        res = fetch_team_workspace_seat_stats(
            _make_jwt(),
            "ws-team-1",
            workspace_name="AlphaTeam",
            session=object(),
            session_get=fake_get,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["pending_invites"], 2)
        self.assertEqual(
            res["pending_invites_detail"],
            [
                {"id": "inv-p1", "email_address": "p1@example.com", "created_time": "2026-05-01T10:00:00Z"},
                {"id": "inv-p2", "email_address": "p2@example.com", "created_time": "2026-05-02T11:30:00Z"},
            ],
        )

    def test_revoke_invites_auto_fetches_pending_and_falls_back_to_invite_id(self) -> None:
        calls: list[tuple[str, str, dict | None, dict]] = []

        def fake_request(_sess, method: str, url: str, **kwargs):
            calls.append((method, url, kwargs.get("json"), dict(kwargs.get("headers") or {})))
            if method == "GET" and "/invites?offset=0&limit=100" in url:
                return _FakeResp(
                    200,
                    {
                        "items": [
                            {"id": "inv-1", "email_address": "a@example.com", "status": 2},
                            {"id": "inv-2", "email_address": "b@example.com", "status": 2},
                            {"id": "", "email_address": "c@example.com", "status": 2},
                            {"id": "inv-done", "email_address": "done@example.com", "status": 3},
                        ]
                    },
                )
            if method == "DELETE" and url.endswith("/backend-api/accounts/ws-99/invites"):
                em = (kwargs.get("json") or {}).get("email_address")
                if em == "a@example.com":
                    return _FakeResp(200, {"ok": True})
                if em == "b@example.com":
                    return _FakeResp(405, {"detail": "method not allowed"})
                if em == "c@example.com":
                    return _FakeResp(404, {"detail": "invite not found"})
            if method == "DELETE" and url.endswith("/backend-api/accounts/ws-99/invites/inv-2"):
                return _FakeResp(204, None)
            return _FakeResp(500, {"detail": "unexpected"})

        res = revoke_team_workspace_invites(
            _make_jwt(),
            "ws-99",
            target_emails=None,
            pending_invites_detail=None,
            session=object(),
            session_request=fake_request,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["revoked"], ["a@example.com", "b@example.com"])
        self.assertEqual(res["revoked_count"], 2)
        self.assertEqual(res["failed_count"], 1)
        self.assertEqual(res["failed"][0]["email"], "c@example.com")
        self.assertIn("invite not found", res["failed"][0]["error"])

        # Verify required headers on DELETE
        del_calls = [c for c in calls if c[0] == "DELETE"]
        self.assertEqual(len(del_calls), 4)  # a (200), b (405) -> b/inv-2 (204), c (404 no id)
        for _m, _u, _body, hdrs in del_calls:
            self.assertEqual(hdrs.get("ChatGPT-Account-Id"), "ws-99")
            self.assertTrue(str(hdrs.get("Authorization") or "").startswith("Bearer "))
            self.assertTrue(str(hdrs.get("x-openai-target-path") or "").startswith("/backend-api/accounts/ws-99/invites"))

    def test_revoke_invites_api_endpoint_checks_role_refreshes_stats_and_broadcasts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = WorkbenchRuntime(db_path=Path(tmp) / "team_api.db", auto_migrate_legacy=False)
            app = create_app(runtime, web_dist_dir=Path(tmp) / "no_dist")
            client = TestClient(app)
            sub_q = runtime.bus.subscribe()
            try:
                runtime.accounts.upsert_account({"email": "owner@example.com", "account_type": "team"})
                runtime.accounts.upsert_session(
                    "owner@example.com",
                    {
                        "access_token": _make_jwt("user-owner-1"),
                        "team_role": "primary_owner",
                        "team_seat_stats": {
                            "status": "ok",
                            "pending_invites": 2,
                            "pending_emails": ["p1@example.com", "p2@example.com"],
                            "pending_invites_detail": [
                                {"id": "inv-1", "email_address": "p1@example.com", "created_time": "2026-05-01T00:00:00Z"},
                                {"id": "inv-2", "email_address": "p2@example.com", "created_time": "2026-05-02T00:00:00Z"},
                            ],
                        },
                    },
                )
                runtime.accounts.upsert_account({"email": "member@example.com", "account_type": "team"})
                runtime.accounts.upsert_session("member@example.com", {"access_token": _make_jwt("user-mem-1")})

                # 1) Member role is rejected with 403
                member_v4 = {
                    "status": "ok",
                    "team_role": "member",
                    "team_workspaces": [{"account_id": "ws-1", "name": "MyTeam", "plan_type": "team"}],
                    "workspaces": [],
                    "plan_types": ["team"],
                }
                with (
                    patch("workbench.api.routes_accounts.build_token_check_session", return_value=object()),
                    patch("workbench.api.routes_accounts.check_v4_campaigns", return_value=member_v4),
                ):
                    r_forbidden = client.post("/api/accounts/member@example.com/team-invites/revoke", json={})
                self.assertEqual(r_forbidden.status_code, 403)

                # 2) Owner succeeds, triggers seat stats refresh, persists to DB, and broadcasts account_updated
                owner_v4 = {
                    "status": "ok",
                    "team_role": "primary_owner",
                    "team_workspaces": [{"account_id": "ws-1", "name": "MyTeam", "plan_type": "team"}],
                    "workspaces": [{"account_id": "ws-1", "name": "MyTeam", "plan_type": "team"}],
                    "plan_types": ["team"],
                }
                refreshed_stats = {
                    "status": "ok",
                    "workspace_id": "ws-1",
                    "workspace_name": "MyTeam",
                    "seats_in_use": 2,
                    "seats_entitled": 5,
                    "pending_invites": 1,
                    "pending_emails": ["p2@example.com"],
                    "pending_invites_detail": [
                        {"id": "inv-2", "email_address": "p2@example.com", "created_time": "2026-05-02T00:00:00Z"}
                    ],
                }
                revoke_output = {
                    "status": "ok",
                    "revoked": ["p1@example.com"],
                    "failed": [],
                    "revoked_count": 1,
                    "failed_count": 0,
                }
                with (
                    patch("workbench.api.routes_accounts.build_token_check_session", return_value=object()),
                    patch("workbench.api.routes_accounts.check_v4_campaigns", return_value=owner_v4),
                    patch("workbench.api.routes_accounts.revoke_team_workspace_invites", return_value=revoke_output) as mock_rev,
                    patch("workbench.api.routes_accounts.fetch_team_workspace_seat_stats", return_value=refreshed_stats) as mock_seat,
                ):
                    r_ok = client.post(
                        "/api/accounts/owner@example.com/team-invites/revoke",
                        json={"emails": ["p1@example.com"]},
                    )
                self.assertEqual(r_ok.status_code, 200)
                data = r_ok.json()
                self.assertTrue(data["ok"])
                self.assertEqual(data["email"], "owner@example.com")
                self.assertEqual(data["revoked"], ["p1@example.com"])
                self.assertEqual(data["revoked_count"], 1)
                self.assertEqual(data["failed_count"], 0)
                self.assertEqual(data["team_seat_stats"]["pending_invites"], 1)
                self.assertEqual(mock_rev.call_count, 1)
                self.assertEqual(mock_seat.call_count, 1)

                # Persisted in DB
                detail = runtime.accounts.get_account_detail("owner@example.com")
                self.assertEqual(detail["team_seat_stats"]["pending_invites"], 1)
                self.assertEqual(detail["team_seat_stats"]["pending_emails"], ["p2@example.com"])

                # Broadcasted account_updated event
                events = []
                while not sub_q.empty():
                    events.append(sub_q.get_nowait())
                self.assertTrue(
                    any(e.get("type") == "account_updated" and (e.get("data") or {}).get("email") == "owner@example.com" for e in events)
                )
            finally:
                runtime.bus.unsubscribe(sub_q)
                client.close()
                runtime.close()


class PasswordAutoGenAndPresetsTests(unittest.TestCase):
    def test_generate_strong_password_meets_complexity(self) -> None:
        pw1 = generate_strong_password(16)
        pw2 = generate_strong_password(16)
        self.assertEqual(len(pw1), 16)
        self.assertNotEqual(pw1, pw2)
        self.assertTrue(any(c.islower() for c in pw1))
        self.assertTrue(any(c.isupper() for c in pw1))
        self.assertTrue(any(c.isdigit() for c in pw1))
        self.assertTrue(any(c in "!@#$%^&*" for c in pw1))

    def test_catalog_contains_password_update_node_and_new_builtin_presets(self) -> None:
        self.assertIn("password_update", PIPELINE_ALLOWED_STEPS)
        nodes = {n["id"]: n for n in PIPELINE_NODE_CATALOG}
        self.assertIn("password_update", nodes)
        self.assertTrue(nodes["password_update"]["default_config"]["auto_generate"])

        presets = {p["id"]: p for p in PIPELINE_DEFAULT_PRESETS}
        self.assertIn("preset_buy_account_wash", presets)
        self.assertIn("preset_batch_rt_prep", presets)

        wash = presets["preset_buy_account_wash"]
        self.assertEqual(
            [s["id"] for s in wash["steps"]],
            ["protocol_login", "rotate_mfa", "password_update", "logout_devices", "rt_auth", "liveness"],
        )
        self.assertFalse(wash["steps"][0]["config"]["allow_cookie_refresh"])
        self.assertTrue(wash["steps"][1]["config"]["refresh_session_after_enable"])
        self.assertTrue(wash["steps"][2]["config"]["auto_generate"])
        self.assertTrue(wash["steps"][2]["config"]["headless"])
        self.assertEqual(wash["steps"][3]["config"]["mode"], "all")
        self.assertTrue(wash["steps"][3]["config"]["relogin_after"])
        self.assertFalse(wash["steps"][4]["config"]["auto_relogin"])
        self.assertTrue(wash["steps"][4]["config"]["allow_browser_fallback"])
        self.assertFalse(wash["steps"][5]["config"]["auto_relogin"])
        self.assertTrue(wash["steps"][5]["config"]["detect_plan"])

        rt_prep = presets["preset_batch_rt_prep"]
        self.assertEqual([s["id"] for s in rt_prep["steps"]], ["rt_auth", "liveness"])
        self.assertTrue(rt_prep["steps"][0]["config"]["auto_relogin"])
        self.assertTrue(rt_prep["steps"][0]["config"]["allow_browser_fallback"])
        self.assertFalse(rt_prep["steps"][1]["config"]["auto_relogin"])
        self.assertTrue(rt_prep["steps"][1]["config"]["detect_plan"])

    def test_password_update_auto_generates_and_persists_and_runs_in_wash_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = WorkbenchRuntime(db_path=os.path.join(tmp, "pw.db"), auto_migrate_legacy=False)
            try:
                runtime.accounts.upsert_account(
                    MailAccount("wash@example.com", "", "", "", "", openai_password="OldPassword123!")
                )
                captured_passwords: list[str] = []

                def fake_browser_pw_update(account, _storage, *, new_password, **_kw):
                    captured_passwords.append(new_password)
                    return {"password_status": "updated", "storage_state_json": '{"cookies":[]}'}

                # 1) Empty new_password with auto_generate=True -> generates 16-char strong password & saves to DB
                with patch("workbench.jobs.engine.run_browser_password_update", side_effect=fake_browser_pw_update):
                    rec = runtime.engine.submit_task(
                        "password_update",
                        ["wash@example.com"],
                        config={"auto_generate": True, "headless": True},
                    )
                    self.assertTrue(runtime.engine.wait_for_task_completion(rec["task_id"], timeout=5.0))
                detail = runtime.tasks.get_task_detail(rec["task_id"])
                self.assertEqual(detail["succeeded"], 1)
                self.assertEqual(len(captured_passwords), 1)
                gen_pw = captured_passwords[0]
                self.assertEqual(len(gen_pw), 16)
                saved = runtime.accounts.get_account("wash@example.com")
                self.assertEqual(saved.openai_password, gen_pw)
                # Plaintext password must not appear in task item message
                self.assertNotIn(gen_pw, detail["items"][0]["message"])

                # 2) Empty new_password with auto_generate=False -> fails validation
                rec_fail = runtime.engine.submit_task(
                    "password_update",
                    ["wash@example.com"],
                    config={"auto_generate": False, "new_password": ""},
                )
                self.assertTrue(runtime.engine.wait_for_task_completion(rec_fail["task_id"], timeout=5.0))
                self.assertEqual(runtime.tasks.get_task_detail(rec_fail["task_id"])["failed"], 1)

                # 3) Full preset_buy_account_wash executes all 6 steps in order
                trace: list[str] = []
                for step_id in ("protocol_login", "rotate_mfa", "logout_devices", "rt_auth", "liveness"):
                    runtime.engine.register_handler(
                        step_id,
                        lambda a, s, c, ev, log, _sid=step_id: (trace.append(_sid), {"message": f"{_sid} ok"})[1],
                    )
                wash_preset = next(p for p in PIPELINE_DEFAULT_PRESETS if p["id"] == "preset_buy_account_wash")
                with patch("workbench.jobs.engine.run_browser_password_update", side_effect=fake_browser_pw_update):
                    rec_pipe = runtime.engine.submit_task(
                        "pipeline",
                        ["wash@example.com"],
                        config={"steps": wash_preset["steps"]},
                    )
                    self.assertTrue(runtime.engine.wait_for_task_completion(rec_pipe["task_id"], timeout=5.0))
                pipe_detail = runtime.tasks.get_task_detail(rec_pipe["task_id"])
                self.assertEqual(pipe_detail["succeeded"], 1)
                self.assertEqual(trace, ["protocol_login", "rotate_mfa", "logout_devices", "rt_auth", "liveness"])
                self.assertEqual(len(captured_passwords), 2)
                self.assertEqual(runtime.accounts.get_account("wash@example.com").openai_password, captured_passwords[1])
            finally:
                runtime.close()


class SplitCompatibilityAndDeadCodeTests(unittest.TestCase):
    def test_repo_accounts_reexports_all_session_codec_symbols(self) -> None:
        expected_symbols = [
            "compact_storage_state_json",
            "compact_session_json",
            "parse_iso_to_unix",
            "jwt_exp_unix",
            "extract_plan_expiry",
            "extract_team_role",
            "_compute_promo_eligible_flag",
            "_apply_clear_fields",
            "_split_session_payload",
            "_rehydrate_session_row",
            "row_to_mail_account",
            "_account_row_to_api_summary",
            "parse_storage_state_cookies",
        ]
        for sym in expected_symbols:
            self.assertTrue(hasattr(session_codec, sym), f"Missing {sym} in session_codec")
            self.assertTrue(hasattr(repo_accounts, sym), f"Missing re-export {sym} in repo_accounts")
            self.assertIs(getattr(repo_accounts, sym), getattr(session_codec, sym))

        cookies = repo_accounts.parse_storage_state_cookies(
            json.dumps({"cookies": [{"name": "oai-did", "value": "abc"}, {"name": ""}]})
        )
        self.assertEqual(cookies, [{"name": "oai-did", "value": "abc"}])
        self.assertEqual(repo_accounts.parse_storage_state_cookies("not-json"), [])

        repo_lines = len(Path(repo_accounts.__file__).read_text(encoding="utf-8").splitlines())
        self.assertLess(repo_lines, 950)


if __name__ == "__main__":
    unittest.main()
