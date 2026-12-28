"""Unit & TaskEngine integration tests for ChatGPT / Codex remaining quota check (wham/usage)."""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.app_models import MailAccount
from workbench.api.context import WorkbenchRuntime
from workbench.protocol.quota_check import check_quota_for_account, normalize_wham_usage


def _make_jwt(claims: dict) -> str:
    h = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    p = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{h}.{p}.sig"


class QuotaNormalizationTests(unittest.TestCase):
    def test_normalize_plus_dual_windows(self) -> None:
        raw = {
            "plan_type": "plus",
            "rate_limit": {
                "allowed": True,
                "limit_reached": False,
                "primary_window": {
                    "used_percent": 25,
                    "limit_window_seconds": 18000,
                    "reset_after_seconds": 12000,
                    "reset_at": 1798236273,
                },
                "secondary_window": {
                    "used_percent": 40,
                    "limit_window_seconds": 604800,
                    "reset_after_seconds": 400000,
                    "reset_at": 1798600000,
                },
            },
            "credits": {"has_credits": False, "unlimited": False, "overage_limit_reached": False, "balance": None},
        }
        q = normalize_wham_usage(raw, checked_at="2026-12-26T02:10:00Z")
        self.assertEqual(q["plan_type"], "plus")
        self.assertTrue(q["allowed"])
        self.assertEqual(q["primary_window"]["label"], "5h")
        self.assertEqual(q["primary_window"]["remaining_percent"], 75)
        self.assertEqual(q["secondary_window"]["label"], "周")
        self.assertEqual(q["secondary_window"]["remaining_percent"], 60)
        self.assertEqual(q["summary_text"], "5h 剩 75% / 周 剩 60%")

    def test_normalize_team_limit_reached(self) -> None:
        raw = {
            "plan_type": "self_serve_business_prolite",
            "account_id": "ws-team-1",
            "rate_limit": {
                "allowed": False,
                "limit_reached": True,
                "primary_window": {
                    "used_percent": 100,
                    "limit_window_seconds": 604800,
                    "reset_after_seconds": 3600,
                    "reset_at": 1798806507,
                },
                "secondary_window": None,
            },
            "model_usage": {"gpt-6-astra": {"available": False, "available_at": 1798806507}},
        }
        q = normalize_wham_usage(raw, workspace_name="MyTeam")
        self.assertTrue(q["limit_reached"])
        self.assertEqual(q["workspace_name"], "MyTeam")
        self.assertEqual(q["summary_text"], "已限流 (周 剩 0%)")
        self.assertFalse(q["model_usage"]["gpt-6-astra"]["available"])


class QuotaProtocolAndTaskTests(unittest.TestCase):
    def test_check_quota_refreshes_on_401_via_rt_dot_and_sends_workspace_header(self) -> None:
        old_at = _make_jwt({"exp": 1999999999})
        new_at = _make_jwt(
            {
                "exp": 1999999999,
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "ws-team-42",
                    "chatgpt_plan_type": "team",
                },
            }
        )
        acct = MailAccount(
            email="team@icloud.com",
            password="",
            client_id="",
            refresh_token="",
            raw="team@icloud.com",
            account_type="team",
            openai_rt="rt.1_old",
        )
        seen_headers: list[dict] = []

        class _FakeHttp:
            def __init__(self) -> None:
                self.calls = 0

            def get(self, url, headers=None, timeout=20):
                self.calls += 1
                seen_headers.append(dict(headers or {}))
                if self.calls == 1:
                    return SimpleNamespace(status_code=401, text='{"error":{"code":"token_revoked"}}', json=lambda: {})
                return SimpleNamespace(
                    status_code=200,
                    text="{}",
                    json=lambda: {
                        "plan_type": "self_serve_business_prolite",
                        "account_id": "ws-team-42",
                        "rate_limit": {
                            "allowed": True,
                            "limit_reached": False,
                            "primary_window": {
                                "used_percent": 10,
                                "limit_window_seconds": 604800,
                                "reset_after_seconds": 500000,
                                "reset_at": 1798806507,
                            },
                            "secondary_window": None,
                        },
                    },
                )

            def close(self) -> None:
                pass

        rotated_box: list[str] = []
        with (
            patch("workbench.protocol.quota_check.open_win_chrome_curl_session", return_value=_FakeHttp()),
            patch(
                "workbench.protocol.quota_check.refresh_access_token_via_rt",
                return_value={"access_token": new_at, "refresh_token": "rt.1_rotated", "id_token": "idt"},
            ),
        ):
            res = check_quota_for_account(
                acct,
                {"access_token": old_at, "team_workspaces": [{"id": "ws-team-42", "name": "MyTeam", "plan_type": "team"}]},
                on_rt_rotated=rotated_box.append,
            )

        self.assertEqual(rotated_box, ["rt.1_rotated"])
        self.assertEqual(res["rotated_rt"], "rt.1_rotated")
        self.assertEqual(res["quota"]["primary_window"]["remaining_percent"], 90)
        self.assertEqual(seen_headers[-1].get("chatgpt-account-id"), "ws-team-42")

    def test_task_engine_quota_check_persists_and_projects_to_summary_and_detail(self) -> None:
        with tempfile.TemporaryDirectory(prefix="quota_task_") as tmp:
            rt = WorkbenchRuntime(db_path=Path(tmp) / "workbench.db")
            try:
                rt.accounts.upsert_account(
                    MailAccount("plus@icloud.com", "", "", "", "", account_type="plus")
                )
                rt.accounts.upsert_session("plus@icloud.com", {"access_token": _make_jwt({"exp": 1999999999})})
                fake_quota = normalize_wham_usage(
                    {
                        "plan_type": "plus",
                        "rate_limit": {
                            "allowed": True,
                            "limit_reached": False,
                            "primary_window": {
                                "used_percent": 15,
                                "limit_window_seconds": 18000,
                                "reset_after_seconds": 10000,
                                "reset_at": 1798236273,
                            },
                            "secondary_window": {
                                "used_percent": 30,
                                "limit_window_seconds": 604800,
                                "reset_after_seconds": 300000,
                                "reset_at": 1798500000,
                            },
                        },
                    }
                )
                with patch(
                    "workbench.jobs.engine.check_quota_for_account",
                    return_value={"quota": fake_quota, "refreshed_session": {}, "rotated_rt": ""},
                ):
                    task = rt.engine.submit_task("quota_check", ["plus@icloud.com"], config={"concurrency": 1})
                    self.assertTrue(rt.engine.wait_for_task_completion(task["task_id"], timeout=5.0))

                detail = rt.accounts.get_account_detail("plus@icloud.com")
                self.assertIsNotNone(detail)
                self.assertEqual(detail["quota"]["summary_text"], "5h 剩 85% / 周 剩 70%")

                listed = rt.accounts.query_accounts(search="plus@icloud.com")
                self.assertEqual(listed["total"], 1)
                self.assertEqual(listed["items"][0]["quota"]["primary_window"]["remaining_percent"], 85)
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
