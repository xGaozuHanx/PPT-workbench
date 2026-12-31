"""Unit & API integration tests for the Team Pull Center module."""
from __future__ import annotations

import base64
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.app_models import MailAccount
from workbench.api.app import create_app
from workbench.api.context import WorkbenchRuntime
from workbench.protocol.team_pull import (
    activate_team_workspace_for_member,
    pick_clean_us_proxy_for_browser,
    remove_team_workspace_member,
    resolve_us_residential_proxy_template,
    send_team_workspace_invites,
)


def _make_jwt(claims: dict) -> str:
    h = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    p = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{h}.{p}.sig"


class TeamPullProtocolTests(unittest.TestCase):
    def test_send_team_workspace_invites_splits_invited_and_errored(self) -> None:
        class _FakeSess:
            def post(self, url, headers=None, data=None, timeout=25):
                body = json.loads(data or "{}")
                assert body["email_addresses"] == ["a@icloud.com", "b@icloud.com"]
                assert headers["ChatGPT-Account-Id"] == "ws-1"
                return SimpleNamespace(
                    status_code=200,
                    text="{}",
                    json=lambda: {
                        "account_invites": [{"email_address": "a@icloud.com"}],
                        "errored_emails": [{"email_address": "b@icloud.com", "error": "already_member"}],
                    },
                )

        res = send_team_workspace_invites("tok", "ws-1", ["a@icloud.com", "b@icloud.com", "a@icloud.com"], session=_FakeSess())
        self.assertTrue(res["ok"])
        self.assertEqual(res["invited"], ["a@icloud.com"])
        self.assertEqual(len(res["failed"]), 1)
        self.assertEqual(res["failed"][0]["email"], "b@icloud.com")

    def test_activate_team_workspace_refreshes_on_401_and_extracts_created_ts(self) -> None:
        calls: list[str] = []

        class _FakeSess:
            def get(self, url, headers=None, timeout=25):
                calls.append(url)
                if "accounts/check/v4" in url and headers.get("Authorization") == "Bearer old":
                    return SimpleNamespace(status_code=401, text="{}", json=lambda: {})
                if "/api/auth/session" in url:
                    return SimpleNamespace(status_code=200, text="{}", json=lambda: {"accessToken": "fresh-at"})
                return SimpleNamespace(
                    status_code=200,
                    text="{}",
                    json=lambda: {
                        "user_created_at": 1786259343,
                        "accounts": {
                            "ws-99": {
                                "account": {"name": "MyTeam", "account_user_role": "standard-user", "is_deactivated": False},
                                "entitlement": {"subscription_plan": "chatgptteamplan"},
                            }
                        },
                    },
                )

        res = activate_team_workspace_for_member("old", "ws-99", session=_FakeSess())
        self.assertTrue(res["joined"])
        self.assertEqual(res["refreshed_access_token"], "fresh-at")
        self.assertEqual(res["workspace_name"], "MyTeam")
        self.assertEqual(res["openai_created_ts"], 1786259343)
        self.assertEqual(len(calls), 3)

    def test_remove_member_handles_200(self) -> None:
        class _FakeSess:
            def delete(self, url, headers=None, timeout=20):
                assert url.endswith("/backend-api/accounts/ws-1/users/u-42")
                return SimpleNamespace(status_code=200, text="{}", json=lambda: {})

        res = remove_team_workspace_member("tok", "ws-1", "u-42", session=_FakeSess())
        self.assertTrue(res["ok"])

    def test_resolve_and_pick_clean_us_proxy_prefers_lowest_risk_grade_a(self) -> None:
        settings = {
            "local_proxy": "http://127.0.0.1:7890",
            "payment_dynamic_proxies": "socks5h://u1-region-US-sid-abcd1234-t-20:p1@proxy.example.com:3010",
        }
        tpl = resolve_us_residential_proxy_template(settings, sticky_minutes=30)
        self.assertIn("-region-US-", tpl)
        self.assertIn("-t-30:", tpl)

        fake_screen = {
            "total": 3,
            "grade_a": 2,
            "grade_b": 0,
            "dirty": 1,
            "failed": 0,
            "items": [
                {"grade": "A", "ip": "1.1.1.2", "country": "US", "region": "NY", "city": "NYC", "risk_score": 8, "latency_ms": 2000, "proxy": "socks5h://slow"},
                {"grade": "A", "ip": "1.1.1.1", "country": "US", "region": "GA", "city": "Macon", "risk_score": 2, "latency_ms": 4000, "proxy": "socks5h://cleanest"},
                {"grade": "C", "ip": "1.1.1.3", "country": "US", "region": "CA", "city": "LA", "risk_score": 80, "latency_ms": 500, "proxy": "socks5h://dirty"},
            ],
        }
        picked = pick_clean_us_proxy_for_browser(settings, screener=lambda *_a, **_kw: fake_screen)
        self.assertTrue(picked["ok"])
        self.assertEqual(picked["dynamic_proxy"], "socks5h://cleanest")
        self.assertEqual(picked["node"]["ip"], "1.1.1.1")
        self.assertEqual(picked["node"]["grade"], "A")


class TeamPullTaskAndApiTests(unittest.TestCase):
    def test_team_join_task_and_api_endpoints(self) -> None:
        now = int(time.time())
        valid_at = _make_jwt({"exp": now + 86400})
        with tempfile.TemporaryDirectory(prefix="team_pull_") as tmp:
            rt = WorkbenchRuntime(db_path=Path(tmp) / "workbench.db")
            try:
                rt.accounts.upsert_account(MailAccount("owner@icloud.com", "pw", "", "", "owner@icloud.com", account_type="team", group="iCloud"))
                rt.accounts.upsert_session(
                    "owner@icloud.com",
                    {
                        "access_token": valid_at,
                        "storage_state_json": json.dumps({"cookies": [{"name": "a", "value": "b"}]}),
                        "team_role": "primary_owner",
                        "plan_exp": now + 7200,
                    },
                )
                rt.accounts.upsert_account(MailAccount("oldfree@icloud.com", "pw", "", "", "oldfree@icloud.com", account_type="free", group="iCloud"))
                rt.accounts.upsert_session(
                    "oldfree@icloud.com",
                    {"access_token": valid_at, "openai_created_ts": now - 130 * 86400},
                )
                rt.accounts.upsert_account(MailAccount("newfree@icloud.com", "pw", "", "", "newfree@icloud.com", account_type="free", group="iCloud"))
                rt.accounts.upsert_session(
                    "newfree@icloud.com",
                    {"access_token": valid_at, "openai_created_ts": now - 5 * 86400},
                )

                app = create_app(runtime=rt)
                client = TestClient(app)

                # 1. List owners
                r_own = client.get("/api/team-pull/owners")
                self.assertEqual(r_own.status_code, 200)
                self.assertEqual([x["email"] for x in r_own.json()["items"]], ["owner@icloud.com"])

                # 2. Candidates sorted oldest first & filterable by min_age_days
                r_cand = client.get("/api/team-pull/candidates?min_age_days=90")
                self.assertEqual(r_cand.status_code, 200)
                self.assertEqual([x["email"] for x in r_cand.json()["items"]], ["oldfree@icloud.com"])

                # 3. Open billing browser with clean US IP
                with (
                    patch(
                        "workbench.api.routes_team_pull.pick_clean_us_proxy_for_browser",
                        return_value={
                            "ok": True,
                            "local_proxy": "http://127.0.0.1:7890",
                            "dynamic_proxy": "socks5h://clean-us",
                            "node": {"grade": "A", "ip": "47.1.2.3", "country": "US", "region": "TX", "city": "Austin"},
                            "summary": {"total": 8, "grade_a": 2, "grade_b": 0, "dirty": 0, "failed": 6},
                        },
                    ),
                    patch.object(rt.engine, "launch_interactive", return_value={"ok": True, "mode": "cookie_login", "email": "owner@icloud.com"}) as mock_launch,
                ):
                    r_br = client.post("/api/team-pull/owners/owner@icloud.com/open-billing-browser", json={"sample_count": 8})
                    self.assertEqual(r_br.status_code, 200)
                    self.assertEqual(r_br.json()["node"]["ip"], "47.1.2.3")
                    mock_launch.assert_called_once()

                # 4. Invite and auto-join end-to-end
                with (
                    patch(
                        "workbench.api.routes_team_pull._resolve_owner_context",
                        return_value=(rt.accounts.get_account("owner@icloud.com"), {}, valid_at, "", "ws-77", "MyTeam", None),
                    ),
                    patch(
                        "workbench.api.routes_team_pull.send_team_workspace_invites",
                        return_value={"ok": True, "http_status": 200, "invited": ["oldfree@icloud.com"], "failed": [], "error": ""},
                    ),
                    patch(
                        "workbench.jobs.engine.activate_team_workspace_for_member",
                        return_value={"joined": True, "http_status": 200, "role": "standard-user", "workspace_name": "MyTeam", "openai_created_ts": now - 130 * 86400},
                    ),
                ):
                    r_inv = client.post(
                        "/api/team-pull/owners/owner@icloud.com/invite-and-join",
                        json={"emails": ["oldfree@icloud.com"], "auto_join": True, "auto_phone_verify": False, "auto_enable_mfa": False},
                    )
                    self.assertEqual(r_inv.status_code, 200)
                    body = r_inv.json()
                    self.assertEqual(body["invited"], ["oldfree@icloud.com"])
                    tid = body["task"]["task_id"]
                    self.assertTrue(rt.engine.wait_for_task_completion(tid, timeout=5.0))

                updated = rt.accounts.get_account_detail("oldfree@icloud.com")
                assert updated is not None
                self.assertEqual(updated["account_type"], "team")
                self.assertEqual(updated["team_role"], "member")
            finally:
                rt.close()

    def test_candidates_promo_filter_not_eligible_and_exclude_eligible(self) -> None:
        now = int(time.time())
        valid_at = _make_jwt({"exp": now + 86400})
        with tempfile.TemporaryDirectory(prefix="team_pull_promo_") as tmp:
            rt = WorkbenchRuntime(db_path=Path(tmp) / "workbench.db")
            try:
                rt.accounts.upsert_account(MailAccount("notrial@icloud.com", "pw", "", "", "notrial@icloud.com", account_type="free", group="iCloud"))
                rt.accounts.upsert_session(
                    "notrial@icloud.com",
                    {"access_token": valid_at, "openai_created_ts": now - 100 * 86400, "promo_eligible": False, "promo_status": "not_eligible"},
                )
                rt.accounts.upsert_account(MailAccount("hastrial@icloud.com", "pw", "", "", "hastrial@icloud.com", account_type="free", group="iCloud"))
                rt.accounts.upsert_session(
                    "hastrial@icloud.com",
                    {"access_token": valid_at, "openai_created_ts": now - 110 * 86400, "promo_eligible": True, "promo_status": "eligible", "promo_eligible_coupons": ["plus-1-month-free"]},
                )
                rt.accounts.upsert_account(MailAccount("unchecked@icloud.com", "pw", "", "", "unchecked@icloud.com", account_type="free", group="iCloud"))
                rt.accounts.upsert_session(
                    "unchecked@icloud.com",
                    {"access_token": valid_at, "openai_created_ts": now - 90 * 86400},
                )

                app = create_app(runtime=rt)
                client = TestClient(app)

                r_no = client.get("/api/team-pull/candidates?promo_filter=not_eligible")
                self.assertEqual(r_no.status_code, 200)
                self.assertEqual([x["email"] for x in r_no.json()["items"]], ["notrial@icloud.com"])

                r_excl = client.get("/api/team-pull/candidates?promo_filter=exclude_eligible")
                self.assertEqual(r_excl.status_code, 200)
                self.assertEqual([x["email"] for x in r_excl.json()["items"]], ["notrial@icloud.com", "unchecked@icloud.com"])

                r_elig = client.get("/api/team-pull/candidates?promo_filter=eligible")
                self.assertEqual(r_elig.status_code, 200)
                self.assertEqual([x["email"] for x in r_elig.json()["items"]], ["hastrial@icloud.com"])

                r_unchk = client.get("/api/team-pull/candidates?promo_filter=unchecked")
                self.assertEqual(r_unchk.status_code, 200)
                self.assertEqual([x["email"] for x in r_unchk.json()["items"]], ["unchecked@icloud.com"])
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
