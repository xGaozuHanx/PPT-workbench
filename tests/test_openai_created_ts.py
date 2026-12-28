"""Unit & integration tests for OpenAI official account registration time (openai_created_ts)."""
from __future__ import annotations

import base64
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from adapters.token_checker import check_me_token
from core.app_models import MailAccount
from workbench.api.context import WorkbenchRuntime


def _make_jwt(claims: dict) -> str:
    h = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    p = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{h}.{p}.sig"


class TokenCheckerCreatedTests(unittest.TestCase):
    def test_check_me_token_parses_created_unix_timestamp(self) -> None:
        token = _make_jwt({"exp": 1999999999})
        resp = SimpleNamespace(
            status_code=200,
            text='{"object":"user","id":"user-1","email":"old@icloud.com","name":"Old","created":1786259343}',
            json=lambda: {
                "object": "user",
                "id": "user-1",
                "email": "old@icloud.com",
                "name": "Old",
                "created": 1786259343,
            },
        )
        res = check_me_token(
            token,
            session=object(),
            session_get=lambda *_args, **_kw: resp,
        )
        self.assertEqual(res["status"], "available", msg=res.get("detail"))
        self.assertEqual(res["created"], 1786259343)

    def test_check_me_token_handles_missing_or_invalid_created(self) -> None:
        token = _make_jwt({"exp": 1999999999})
        resp = SimpleNamespace(
            status_code=200,
            text='{"object":"user","id":"user-2","email":"x@icloud.com","created":"not-a-ts"}',
            json=lambda: {"object": "user", "id": "user-2", "email": "x@icloud.com", "created": "not-a-ts"},
        )
        res = check_me_token(
            token,
            session=object(),
            session_get=lambda *_args, **_kw: resp,
        )
        self.assertEqual(res["status"], "available", msg=res.get("detail"))
        self.assertEqual(res["created"], 0)


class OpenaiCreatedPersistenceAndSortingTests(unittest.TestCase):
    def test_storage_preserves_created_ts_on_partial_merge_and_sorts_zero_last(self) -> None:
        now = int(time.time())
        old_ts = now - 140 * 86400
        new_ts = now - 12 * 86400

        with tempfile.TemporaryDirectory(prefix="created_ts_") as tmp:
            rt = WorkbenchRuntime(db_path=Path(tmp) / "workbench.db")
            try:
                for email in ("old@icloud.com", "new@icloud.com", "unknown@icloud.com"):
                    rt.accounts.upsert_account(
                        MailAccount(
                            email=email,
                            password="",
                            client_id="",
                            refresh_token="",
                            raw=email,
                            account_type="team",
                        )
                    )

                rt.accounts.upsert_session("old@icloud.com", {"openai_created_ts": old_ts, "liveness_status": "alive"})
                rt.accounts.upsert_session("new@icloud.com", {"openai_created_ts": new_ts, "liveness_status": "alive"})
                # Subsequent partial session upsert without openai_created_ts must NOT wipe it
                rt.accounts.upsert_session(
                    "old@icloud.com",
                    {"liveness_status": "alive", "promo_status": "eligible"},
                    merge=True,
                )

                detail = rt.accounts.get_account_detail("old@icloud.com")
                self.assertIsNotNone(detail)
                assert detail is not None
                self.assertEqual(detail["openai_created_ts"], old_ts)
                self.assertTrue(detail["openai_created_at"].endswith("Z"))
                self.assertGreaterEqual(detail["openai_age_days"], 139)

                # Ascending sort: oldest first, unknown (0) last
                asc = rt.accounts.query_accounts(sort_by="openai_created_ts", sort_dir="asc")
                self.assertEqual(
                    [x["email"] for x in asc["items"]],
                    ["old@icloud.com", "new@icloud.com", "unknown@icloud.com"],
                )

                # Descending sort: newest first, unknown (0) still last
                desc = rt.accounts.query_accounts(sort_by="openai_created_ts", sort_dir="desc")
                self.assertEqual(
                    [x["email"] for x in desc["items"]],
                    ["new@icloud.com", "old@icloud.com", "unknown@icloud.com"],
                )
                unknown_row = desc["items"][-1]
                self.assertEqual(unknown_row["openai_created_ts"], 0)
                self.assertEqual(unknown_row["openai_created_at"], "")
                self.assertIsNone(unknown_row["openai_age_days"])
            finally:
                rt.close()

    def test_liveness_and_promo_tasks_persist_openai_created_ts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="created_task_") as tmp:
            rt = WorkbenchRuntime(db_path=Path(tmp) / "workbench.db")
            try:
                rt.accounts.upsert_account(
                    MailAccount("live@icloud.com", "", "", "", "live@icloud.com", account_type="team")
                )
                rt.accounts.upsert_session("live@icloud.com", {"access_token": _make_jwt({"exp": 1999999999})})

                rt.accounts.upsert_account(
                    MailAccount("promo@icloud.com", "", "", "", "promo@icloud.com", account_type="free")
                )
                rt.accounts.upsert_session("promo@icloud.com", {"access_token": _make_jwt({"exp": 1999999999})})

                with patch(
                    "workbench.jobs.engine.check_liveness_for_account",
                    return_value={
                        "ok": True,
                        "status": "available",
                        "detail": "ok",
                        "plan_type": "team",
                        "openai_created_ts": 1786259343,
                    },
                ):
                    t1 = rt.engine.submit_task("liveness", ["live@icloud.com"], config={"concurrency": 1, "auto_relogin": False})
                    self.assertTrue(rt.engine.wait_for_task_completion(t1["task_id"], timeout=5.0))

                detail_a = rt.accounts.get_account_detail("live@icloud.com")
                assert detail_a is not None
                self.assertEqual(detail_a["openai_created_ts"], 1786259343)

                with patch(
                    "workbench.jobs.engine.check_promo_for_account",
                    return_value={
                        "ok": True,
                        "promo_status": "eligible",
                        "promo_summary_state": "eligible",
                        "promo_eligible": True,
                        "promo_checked_at": "2026-12-26T08:00:00Z",
                        "promo_country": "US",
                        "eligible_coupons": [],
                        "promos": {},
                        "v4_campaigns": [],
                        "v4_campaign_details": [],
                        "openai_created_ts": 1795662872,
                    },
                ):
                    t2 = rt.engine.submit_task("promo_check", ["promo@icloud.com"], config={"concurrency": 1, "auto_relogin": False})
                    self.assertTrue(rt.engine.wait_for_task_completion(t2["task_id"], timeout=5.0))

                detail_b = rt.accounts.get_account_detail("promo@icloud.com")
                assert detail_b is not None
                self.assertEqual(detail_b["openai_created_ts"], 1795662872)
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
