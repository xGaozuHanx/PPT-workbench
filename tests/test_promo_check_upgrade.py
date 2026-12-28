from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.app_models import MailAccount
from adapters.token_checker import (
    DEFAULT_COUPON,
    ME_URL,
    PROMO_URL,
    TEAM_COUPON,
    V4_CHECK_URL,
    check_promo_token,
    check_v4_campaigns,
    classify_promo_response,
    normalize_coupon_input,
    parse_coupon_list,
)
from workbench.api.app import create_app
from workbench.api.context import WorkbenchRuntime
from workbench.jobs.engine import TaskEngine
from workbench.protocol.token_promo import check_promo_for_account
from workbench.storage import AccountsRepo, WorkbenchDB


def _jwt(payload: dict) -> str:
    def _part(v: dict) -> str:
        raw = json.dumps(v, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{_part({'alg': 'RS256'})}.{_part(payload)}.sig"


class _Resp:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload, ensure_ascii=False) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class PromoProtocolUpgradeTests(unittest.TestCase):
    def test_normalize_and_parse_coupon_inputs_with_short_urls(self):
        self.assertEqual(
            normalize_coupon_input("https://chatgpt.com/p/WTHH7YCT5WGTRD6H"),
            "WTHH7YCT5WGTRD6H",
        )
        self.assertEqual(
            normalize_coupon_input("chatgpt.com/p/WTHH7YCT5WGTRD6H?ref=share"),
            "WTHH7YCT5WGTRD6H",
        )
        self.assertEqual(
            normalize_coupon_input("https://chatgpt.com/?promo_campaign=plus-1-month-50-pct-off#pricing"),
            "plus-1-month-50-pct-off",
        )
        parsed = parse_coupon_list(
            "https://chatgpt.com/p/WTHH7YCT5WGTRD6H, plus-1-month-free\nTEAM-1-MONTH-FREE plus-1-month-free"
        )
        self.assertEqual(parsed, ["WTHH7YCT5WGTRD6H", "plus-1-month-free", "TEAM-1-MONTH-FREE"])

    def test_classify_promo_response_extracts_redeemed_at_and_reason(self):
        out = classify_promo_response(
            {
                "coupon": TEAM_COUPON,
                "state": "not_eligible",
                "reason": "already_redeemed_by_user",
                "redemption": {
                    "redeemed": True,
                    "redeemed_at": "2026-12-02T10:35:41+00:00",
                    "redeemed_by_user": True,
                    "redeemed_by_workspace": False,
                },
            },
            TEAM_COUPON,
        )
        self.assertEqual(out["status"], "not_eligible")
        self.assertTrue(out["redeemed"])
        self.assertTrue(out["redeemed_by_user"])
        self.assertEqual(out["redeemed_at"], "2026-12-02T10:35:41+00:00")
        self.assertIn("2026-12-02", out["detail"])
        self.assertEqual(out["reason"], "already_redeemed_by_user")

    def test_check_v4_extracts_campaign_details_trial_and_applied_discounts(self):
        token = _jwt({"https://api.openai.com/auth": {"chatgpt_plan_type": "free", "chatgpt_user_id": "user-1"}})
        v4_body = {
            "accounts": {
                "default": {
                    "account": {"account_id": "acc-free", "plan_type": "free", "structure": "personal"},
                    "entitlement": {
                        "has_active_subscription": False,
                        "trial": {"type": "plus_trial", "promo_campaign_id": "plus-trial-14d", "expires_at": "2027-01-15T00:00:00Z"},
                        "applied_discounts": [
                            {"promo_campaign_id": "plus-1-month-free", "percent_off": 100, "ends_at": "2026-11-01T00:00:00Z"}
                        ],
                    },
                    "eligible_promo_campaigns": {
                        "plus": {"id": "plus-1-month-50-pct-off", "percent_off": 50, "duration_months": 1},
                        "go": {"id": "go-2-months-50-pct-off", "percent_off": 50, "duration_months": 2},
                    },
                }
            }
        }
        res = check_v4_campaigns(token, session=object(), session_get=lambda _s, _u, **_kw: _Resp(200, v4_body))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["personal_plan_type"], "free")
        self.assertEqual(res["campaigns"], ["plus-1-month-50-pct-off", "go-2-months-50-pct-off"])
        self.assertEqual(len(res["campaign_details"]), 2)
        self.assertEqual(res["campaign_details"][0]["percent_off"], 50)
        self.assertEqual(res["campaign_details"][1]["duration_months"], 2)
        self.assertEqual(res["entitlement_trial"]["id"], "plus-trial-14d")
        self.assertEqual(res["applied_discounts"][0]["promo_campaign_id"], "plus-1-month-free")

    def test_custom_partner_code_is_never_skipped_and_v4_runs_before_coupons(self):
        plus_token = _jwt(
            {
                "exp": 9999999999,
                "https://api.openai.com/auth": {"chatgpt_plan_type": "plus", "chatgpt_user_id": "user-p"},
            }
        )
        # Direct check_promo_token with external 16-char partner code must NOT skip even on plus plan
        direct_calls: list[str] = []
        custom_res = check_promo_token(
            plus_token,
            coupon="https://chatgpt.com/p/WTHH7YCT5WGTRD6H",
            session=object(),
            session_get=lambda _s, url, **_kw: (direct_calls.append(url) or _Resp(200, {"state": "eligible"})),
        )
        self.assertEqual(custom_res["status"], "eligible")
        self.assertEqual(custom_res["campaign_id"], "WTHH7YCT5WGTRD6H")
        self.assertEqual(len(direct_calls), 1)
        self.assertIn("coupon=WTHH7YCT5WGTRD6H", direct_calls[0])

        # check_promo_for_account must call /me -> v4 -> check_coupon in order, and respect v4 has_team_workspace
        order: list[str] = []

        def fake_get(_sess, url, **_kw):
            if url == ME_URL:
                order.append("me")
                return _Resp(200, {"object": "user", "id": "user-p", "email": "p@example.com", "country": "JP"})
            if url == V4_CHECK_URL:
                order.append("v4")
                return _Resp(
                    200,
                    {
                        "accounts": {
                            "default": {
                                "account": {"account_id": "acc-p", "plan_type": "plus", "structure": "personal"},
                                "entitlement": {"has_active_subscription": True},
                            },
                            "acc-team": {
                                "account": {"account_id": "acc-team", "plan_type": "team", "structure": "workspace", "name": "MyTeam"},
                                "entitlement": {"has_active_subscription": True},
                            },
                        }
                    },
                )
            if PROMO_URL in url:
                order.append(f"coupon:{url.split('coupon=', 1)[1].split('&', 1)[0]}")
                return _Resp(200, {"state": "eligible"})
            raise AssertionError(f"unexpected url {url}")

        class _DummySess:
            def close(self):
                pass

        acct = MailAccount(email="p@example.com", password="", client_id="", refresh_token="", raw="")
        with (
            patch("workbench.protocol.token_promo.build_token_check_session", return_value=_DummySess()),
            patch("adapters.token_checker._default_getter", side_effect=fake_get),
        ):
            out = check_promo_for_account(
                acct,
                {"access_token": plus_token},
                coupons=(TEAM_COUPON, DEFAULT_COUPON, "https://chatgpt.com/p/WTHH7YCT5WGTRD6H"),
                include_v4=True,
                auto_relogin=False,
            )
        # v4 runs before check_coupon; both team-1-month-free (active team ws) and plus-1-month-free (plus personal) are skipped,
        # while custom code WTHH7YCT5WGTRD6H is still queried live.
        self.assertEqual(order, ["me", "v4", "coupon:WTHH7YCT5WGTRD6H"])
        self.assertEqual(out["promo_country"], "JP")
        self.assertEqual(out["team_status"], "skipped")
        self.assertEqual(out["plus_status"], "skipped")
        self.assertEqual(out["eligible_coupons"], ["WTHH7YCT5WGTRD6H"])
        self.assertEqual(out["promo_summary_state"], "eligible")


class PromoStorageFilterAndApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "promo_upgrade.db"
        self.db = WorkbenchDB(self.db_path)
        self.accounts = AccountsRepo(self.db)

    def tearDown(self):
        self.db.close_all()
        self._tmp.cleanup()

    def test_sql_promo_filters_eliminate_false_positives_and_handle_empty_json(self):
        self.accounts.upsert_accounts_bulk(
            [
                MailAccount(email="inelig@test.com", password="", client_id="", refresh_token="", raw=""),
                MailAccount(email="plus_ok@test.com", password="", client_id="", refresh_token="", raw=""),
                MailAccount(email="team_ok@test.com", password="", client_id="", refresh_token="", raw=""),
                MailAccount(email="go_ok@test.com", password="", client_id="", refresh_token="", raw=""),
                MailAccount(email="plus_half@test.com", password="", client_id="", refresh_token="", raw=""),
                MailAccount(email="redeemed@test.com", password="", client_id="", refresh_token="", raw=""),
                MailAccount(email="offline@test.com", password="", client_id="", refresh_token="", raw=""),
                MailAccount(email="unchecked@test.com", password="", client_id="", refresh_token="", raw=""),
                MailAccount(email="custom_ok@test.com", password="", client_id="", refresh_token="", raw=""),
            ]
        )
        # Checked both team-1-month-free & plus-1-month-free, BOTH not_eligible (old LIKE filter had false positive here!)
        self.accounts.upsert_session(
            "inelig@test.com",
            {
                "access_token": "at",
                "promo_status": "not_eligible",
                "promo_summary_state": "not_eligible",
                "promo_eligible": False,
                "promo_eligible_coupons": [],
                "promo_team_status": "not_eligible",
                "promo_plus_status": "not_eligible",
                "promo_checked_at": "2026-12-24T10:00:00+08:00",
                "promos": {
                    "team-1-month-free": {"campaign_id": "team-1-month-free", "status": "not_eligible"},
                    "plus-1-month-free": {"campaign_id": "plus-1-month-free", "status": "not_eligible"},
                },
            },
        )
        self.accounts.upsert_session(
            "plus_ok@test.com",
            {
                "access_token": "at",
                "promo_status": "eligible",
                "promo_eligible": True,
                "promo_eligible_coupons": ["plus-1-month-free"],
                "promo_plus_status": "eligible",
                "promo_team_status": "not_eligible",
                "promo_checked_at": "2026-12-24T10:01:00+08:00",
            },
        )
        self.accounts.upsert_session(
            "team_ok@test.com",
            {
                "access_token": "at",
                "promo_status": "eligible",
                "promo_eligible": True,
                "promo_eligible_coupons": ["team-1-month-free"],
                "promo_team_status": "eligible",
                "promo_plus_status": "not_eligible",
            },
        )
        self.accounts.upsert_session(
            "go_ok@test.com",
            {
                "access_token": "at",
                "promo_status": "eligible",
                "promo_eligible": True,
                "promo_eligible_coupons": ["go-2-months-50-pct-off"],
                "v4_campaigns": ["go-2-months-50-pct-off"],
            },
        )
        self.accounts.upsert_session(
            "plus_half@test.com",
            {
                "access_token": "at",
                "promo_status": "eligible",
                "promo_eligible": True,
                "promo_eligible_coupons": ["plus-1-month-50-pct-off"],
                "v4_campaigns": ["plus-1-month-50-pct-off"],
            },
        )
        # Legacy-style redeemed record (without new promo_redeemed_coupons field)
        self.accounts.upsert_session(
            "redeemed@test.com",
            {
                "access_token": "at",
                "promo_status": "not_eligible",
                "promo_eligible": False,
                "promo_eligible_coupons": [],
                "promos": {
                    "team-1-month-free": {
                        "campaign_id": "team-1-month-free",
                        "status": "not_eligible",
                        "redeemed_by_user": True,
                        "response_body": '{"redemption":{"redeemed_at":"2026-12-01T00:00:00Z"}}',
                    }
                },
            },
        )
        self.accounts.upsert_session(
            "offline@test.com",
            {
                "access_token": "at",
                "promo_status": "offline",
                "promo_summary_state": "offline",
                "promo_eligible": False,
                "promo_team_status": "offline",
                "promo_offline_coupons": ["team-1-month-free"],
            },
        )
        self.accounts.upsert_session(
            "custom_ok@test.com",
            {
                "access_token": "at",
                "promo_status": "eligible",
                "promo_eligible": True,
                "promo_eligible_coupons": ["WTHH7YCT5WGTRD6H"],
            },
        )
        # Force an empty-string promo_json row to guarantee json_valid() guard never throws
        with self.db.write_tx() as conn:
            conn.execute(
                "INSERT INTO account_sessions(email, access_token, promo_json, updated_at) VALUES (?, ?, '', '2026-12-24')",
                ("unchecked@test.com", "at"),
            )

        def emails_for(pf: str) -> set[str]:
            res = self.accounts.query_accounts(promo_filter=pf, page_size=100)
            return {x["email"] for x in res["items"]}

        self.assertEqual(emails_for("plus-1-month-free"), {"plus_ok@test.com"})
        self.assertEqual(emails_for("team-1-month-free"), {"team_ok@test.com"})
        self.assertEqual(emails_for("plus_discount"), {"plus_half@test.com"})
        self.assertEqual(emails_for("go"), {"go_ok@test.com"})
        self.assertEqual(emails_for("redeemed"), {"redeemed@test.com"})
        self.assertEqual(emails_for("offline"), {"offline@test.com"})
        self.assertEqual(emails_for("unchecked"), {"unchecked@test.com"})
        self.assertEqual(emails_for("WTHH7YCT5WGTRD6H"), {"custom_ok@test.com"})
        self.assertEqual(
            emails_for("eligible"),
            {"plus_ok@test.com", "team_ok@test.com", "go_ok@test.com", "plus_half@test.com", "custom_ok@test.com"},
        )
        # Legacy redeemed_at extraction in API summary
        detail = self.accounts.get_account_detail("redeemed@test.com")
        self.assertIsNotNone(detail)
        self.assertEqual(detail["promo_summary_state"], "redeemed")
        self.assertEqual(detail["promo_redeemed_coupons"], ["team-1-month-free"])
        self.assertEqual(detail["promo_details"]["team-1-month-free"]["redeemed_at"], "2026-12-01T00:00:00Z")

    def test_promo_probe_endpoint_and_skip_cache_handler(self):
        runtime = WorkbenchRuntime(db_path=self.db_path, auto_migrate_legacy=False, auto_backup=False)
        app = create_app(runtime)
        try:
            with TestClient(app) as client:
                rt = app.state.runtime
                rt.accounts.upsert_accounts_bulk(
                    [MailAccount(email="probe@test.com", password="", client_id="", refresh_token="", raw="")]
                )
                rt.accounts.upsert_session(
                    "probe@test.com",
                    {
                        "access_token": _jwt({"exp": 9999999999, "https://api.openai.com/auth": {"chatgpt_plan_type": "free"}}),
                        "promo_status": "not_eligible",
                        "promo_eligible": False,
                        "promo_team_status": "not_eligible",
                        "promos": {"team-1-month-free": {"campaign_id": "team-1-month-free", "status": "not_eligible"}},
                    },
                )
                fake_result = {
                    "me": {"status": "available", "country": "US"},
                    "promos": {
                        "WTHH7YCT5WGTRD6H": {
                            "campaign_id": "WTHH7YCT5WGTRD6H",
                            "status": "eligible",
                            "eligible": True,
                            "state": "eligible",
                            "detail": "未兑换",
                            "checked_at": "2026-12-24T12:00:00+08:00",
                        }
                    },
                    "v4": {"status": "ok", "campaigns": [], "campaign_details": [], "plan_types": ["free"]},
                    "promo_status": "eligible",
                    "promo_summary_state": "eligible",
                    "promo_eligible": True,
                    "promo_checked_at": "2026-12-24T12:00:00+08:00",
                    "promo_country": "US",
                    "checked_coupons": ["WTHH7YCT5WGTRD6H"],
                    "eligible_coupons": ["WTHH7YCT5WGTRD6H"],
                    "redeemed_coupons": [],
                    "offline_coupons": [],
                    "team_status": "",
                    "plus_status": "",
                    "v4_campaigns": [],
                    "v4_campaign_details": [],
                    "entitlement_trial": None,
                    "applied_discounts": [],
                    "refreshed_session": {},
                }
                with patch("workbench.api.routes_accounts.check_promo_for_account", return_value=fake_result):
                    resp = client.post(
                        "/api/accounts/probe@test.com/promo-probe",
                        json={"custom_coupons": "https://chatgpt.com/p/WTHH7YCT5WGTRD6H", "merge_promos": True},
                    )
                self.assertEqual(resp.status_code, 200, resp.text)
                data = resp.json()
                self.assertTrue(data["ok"])
                self.assertEqual(data["checked_coupons"], ["WTHH7YCT5WGTRD6H"])
                self.assertIn("WTHH7YCT5WGTRD6H", data["eligible_coupons"])
                # Merged promos keeps historical team-1-month-free alongside new WTHH7YCT5WGTRD6H
                self.assertIn("team-1-month-free", data["merged_promos"])
                self.assertIn("WTHH7YCT5WGTRD6H", data["merged_promos"])

                detail_resp = client.get("/api/accounts/probe@test.com")
                self.assertEqual(detail_resp.status_code, 200)
                detail = detail_resp.json()
                self.assertEqual(detail["promo_country"], "US")
                self.assertIn("WTHH7YCT5WGTRD6H", detail["eligible_coupons"])
                self.assertIn("team-1-month-free", detail["promo_details"])

                # Verify handle_promo_check skips when only_unchecked=True on an already checked account
                with patch.object(TaskEngine, "_execute_item", wraps=rt.engine._execute_item):
                    out = rt.engine._execute_item(
                        "t-skip",
                        "promo_check",
                        "probe@test.com",
                        {"only_unchecked": True},
                        stop_event=__import__("threading").Event(),
                    )
                self.assertTrue(out.get("skipped"))
        finally:
            runtime.close()


if __name__ == "__main__":
    unittest.main()
