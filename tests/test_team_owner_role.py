from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path

from adapters.token_checker import (
    check_v4_campaigns,
    classify_workspace_team_role,
    fetch_team_workspace_seat_stats,
    summarize_team_role,
)
from workbench.storage.db import WorkbenchDB
from workbench.storage.repo_accounts import AccountsRepo, extract_team_role


def _make_jwt(user_id: str) -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    payload = {
        "exp": 1999999999,
        "https://api.openai.com/auth": {"chatgpt_user_id": user_id},
    }
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class _FakeResp:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class TeamOwnerRoleTests(unittest.TestCase):
    def test_classify_workspace_team_role_distinguishes_primary_co_owner_and_member(self) -> None:
        self.assertEqual(
            classify_workspace_team_role("account-owner", "user-owner1", "user-owner1"),
            ("primary_owner", True),
        )
        self.assertEqual(
            classify_workspace_team_role("account-owner", "user-owner1", "user-other"),
            ("co_owner", False),
        )
        self.assertEqual(
            classify_workspace_team_role("account-owner", "", ""),
            ("owner", False),
        )
        self.assertEqual(
            classify_workspace_team_role("account-admin", "user-owner1", "user-admin"),
            ("admin", False),
        )
        self.assertEqual(
            classify_workspace_team_role("standard-user", "user-owner1", "user-member"),
            ("member", False),
        )

    def test_check_v4_campaigns_extracts_primary_owner_and_co_owner(self) -> None:
        v4_body = {
            "accounts": {
                "ws-team-1": {
                    "account": {
                        "account_id": "ws-team-1",
                        "plan_type": "team",
                        "structure": "workspace",
                        "name": "MyTeam",
                        "account_user_role": "account-owner",
                        "account_owner_id": "user-primary",
                        "is_deactivated": False,
                    },
                    "entitlement": {"has_active_subscription": True, "expires_at": "2027-01-01T00:00:00+00:00"},
                },
                "personal-1": {
                    "account": {
                        "account_id": "personal-1",
                        "plan_type": "free",
                        "structure": "personal",
                        "is_deactivated": False,
                    },
                    "entitlement": {"has_active_subscription": False},
                },
            }
        }
        primary_res = check_v4_campaigns(
            _make_jwt("user-primary"),
            session=object(),
            session_get=lambda _s, _u, **_kw: _FakeResp(200, v4_body),
        )
        self.assertEqual(primary_res["detected_account_type"], "team")
        self.assertEqual(primary_res["team_role"], "primary_owner")
        self.assertTrue(primary_res["team_workspaces"][0]["is_primary_owner"])
        self.assertEqual(primary_res["team_workspaces"][0]["role"], "account-owner")
        self.assertEqual(primary_res["team_workspaces"][0]["account_owner_id"], "user-primary")

        co_res = check_v4_campaigns(
            _make_jwt("user-co"),
            session=object(),
            session_get=lambda _s, _u, **_kw: _FakeResp(200, v4_body),
        )
        self.assertEqual(co_res["team_role"], "co_owner")
        self.assertFalse(co_res["team_workspaces"][0]["is_primary_owner"])

    def test_repo_persists_and_filters_team_owner_roles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = WorkbenchDB(Path(tmp) / "test.db")
            repo = AccountsRepo(db)
            try:
                repo.upsert_account({"email": "main@example.com", "account_type": "team", "group": "iCloud"})
                repo.upsert_account({"email": "co@example.com", "account_type": "team", "group": "iCloud"})
                repo.upsert_account({"email": "sub@example.com", "account_type": "team", "group": "iCloud"})

                repo.upsert_session(
                    "main@example.com",
                    {
                        "access_token": _make_jwt("user-main"),
                        "has_team_workspace": True,
                        "team_role": "primary_owner",
                        "team_workspaces": [
                            {
                                "account_id": "ws-1",
                                "plan_type": "team",
                                "name": "MyTeam",
                                "role": "account-owner",
                                "account_owner_id": "user-main",
                                "team_role": "primary_owner",
                                "is_primary_owner": True,
                            }
                        ],
                    },
                )
                repo.upsert_session(
                    "co@example.com",
                    {
                        "access_token": _make_jwt("user-co"),
                        "has_team_workspace": True,
                        "team_workspaces": [
                            {
                                "account_id": "ws-1",
                                "plan_type": "team",
                                "name": "MyTeam",
                                "role": "account-owner",
                                "account_owner_id": "user-main",
                            }
                        ],
                    },
                )
                repo.upsert_session(
                    "sub@example.com",
                    {
                        "access_token": _make_jwt("user-sub"),
                        "has_team_workspace": True,
                        "team_workspaces": [
                            {
                                "account_id": "ws-1",
                                "plan_type": "team",
                                "name": "MyTeam",
                                "role": "standard-user",
                                "account_owner_id": "user-main",
                            }
                        ],
                    },
                )

                stats = repo.get_stats()
                self.assertEqual(stats["team_accounts"], 3)
                self.assertEqual(stats["team_owners"], 2)
                self.assertEqual(stats["team_primary_owners"], 1)

                q_primary = repo.query_accounts(account_type="team_primary_owner")
                self.assertEqual([x["email"] for x in q_primary["items"]], ["main@example.com"])
                self.assertEqual(q_primary["items"][0]["team_role"], "primary_owner")

                q_owners = repo.query_accounts(account_type="team_owner")
                self.assertEqual(
                    sorted(x["email"] for x in q_owners["items"]),
                    ["co@example.com", "main@example.com"],
                )

                q_members = repo.query_accounts(account_type="team_member")
                self.assertEqual([x["email"] for x in q_members["items"]], ["sub@example.com"])
                self.assertEqual(q_members["items"][0]["team_role"], "member")

                self.assertEqual(
                    summarize_team_role([{"team_role": "member"}, {"team_role": "primary_owner"}]),
                    "primary_owner",
                )
                self.assertEqual(
                    extract_team_role({"team_workspaces": [{"role": "account-owner", "account_owner_id": "u1"}]}, access_token=_make_jwt("u1")),
                    "primary_owner",
                )
            finally:
                db.close_all()

    def test_fetch_team_workspace_seat_stats_counts_repeated_kicks_and_pending(self) -> None:
        def _fake_get(_sess, url: str, **_kw):
            if "/subscriptions?" in url:
                return _FakeResp(200, {"seats_in_use": 4, "seats_entitled": 5})
            if "/users?" in url:
                return _FakeResp(
                    200,
                    {
                        "total": 4,
                        "items": [
                            {"email": "owner@example.com"},
                            {"email": "stay1@example.com"},
                            {"email": "stay2@example.com"},
                            {"email": "rejoined@example.com"},
                        ],
                    },
                )
            if "/invites?" in url:
                return _FakeResp(
                    200,
                    {
                        "total": 7,
                        "items": [
                            {"email_address": "stay1@example.com", "status": 3},
                            {"email_address": "stay2@example.com", "status": 3},
                            {"email_address": "rejoined@example.com", "status": 3},
                            {"email_address": "rejoined@example.com", "status": 3},  # rejoined once -> kicked once
                            {"email_address": "kicked1@example.com", "status": 3},
                            {"email_address": "pending1@example.com", "status": 2},
                            {"email_address": "pending2@example.com", "status": 2},
                        ],
                    },
                )
            return _FakeResp(404, {})

        res = fetch_team_workspace_seat_stats(
            _make_jwt("user-owner"),
            "ws-abc",
            workspace_name="MyTeam",
            session=object(),
            session_get=_fake_get,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["seats_in_use"], 4)
        self.assertEqual(res["seats_entitled"], 5)
        self.assertEqual(res["total_invites_sent"], 7)
        self.assertEqual(res["accepted_total"], 5)
        self.assertEqual(res["kicked_or_left"], 2)  # kicked1 + 1 earlier departure of rejoined
        self.assertEqual(res["pending_invites"], 2)
        self.assertIn("kicked1@example.com", res["kicked_emails"])
        self.assertIn("rejoined@example.com", res["kicked_emails"])
        self.assertEqual(res["pending_emails"], ["pending1@example.com", "pending2@example.com"])

        with tempfile.TemporaryDirectory() as tmp:
            db = WorkbenchDB(Path(tmp) / "seat.db")
            repo = AccountsRepo(db)
            try:
                repo.upsert_account({"email": "owner@example.com", "account_type": "team"})
                repo.upsert_session("owner@example.com", {"team_role": "primary_owner", "team_seat_stats": res})
                detail = repo.get_account_detail("owner@example.com")
                self.assertIsNotNone(detail)
                self.assertEqual(detail["team_seat_stats"]["kicked_or_left"], 2)
                self.assertEqual(detail["team_seat_stats"]["accepted_total"], 5)
            finally:
                db.close_all()


if __name__ == "__main__":
    unittest.main()
