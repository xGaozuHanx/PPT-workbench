from __future__ import annotations

import base64
import json
import unittest

from adapters.token_checker import (
    DEFAULT_COUPON,
    ME_URL,
    PROMO_URL,
    TEAM_COUPON,
    V4_CHECK_URL,
    build_check_payload,
    check_me_token,
    check_promo_token,
    check_promos_token,
    check_v4_campaigns,
    classify_me_response,
    classify_promo_response,
    token_is_expired,
    token_plan_type,
)


def jwt(payload: dict) -> str:
    def part(value: dict) -> str:
        raw = json.dumps(value, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part(payload)}.signature"


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("invalid json")
        return self._payload


class TokenCheckerTests(unittest.TestCase):
    def setUp(self):
        self.token = jwt(
            {
                "https://api.openai.com/auth": {"chatgpt_plan_type": "free"},
                "https://api.openai.com/profile": {"email": "jwt@example.test"},
            }
        )

    def test_me_response_classification_keeps_non_auth_errors_distinct(self):
        self.assertEqual(classify_me_response(200, {"object": "user"})["status"], "available")
        self.assertEqual(
            classify_me_response(401, {"detail": {"code": "account_deactivated", "message": "Your OpenAI account has been deleted or deactivated."}})["status"],
            "deactivated",
        )
        self.assertEqual(classify_me_response(401)["status"], "expired_or_invalid")
        self.assertEqual(classify_me_response(403)["status"], "forbidden")
        self.assertEqual(classify_me_response(429)["status"], "rate_limited")
        self.assertEqual(classify_me_response(400)["status"], "business_error")
        self.assertEqual(classify_me_response(502)["status"], "unknown")

    def test_me_request_uses_backend_me_and_returns_user_fields(self):
        calls = []

        def getter(_session, url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse(200, {
                "object": "user",
                "id": "user-123",
                "email": "me@example.test",
                "name": "Demo",
                "country": "JP",
            })

        result = check_me_token(
            self.token,
            session=object(),
            session_get=getter,
            timeout=7,
        )

        self.assertEqual(calls[0][0], ME_URL)
        self.assertEqual(calls[0][1]["headers"]["Authorization"], f"Bearer {self.token}")
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["email"], "me@example.test")
        self.assertEqual(result["user_id"], "user-123")
        self.assertEqual(result["country"], "JP")
        self.assertEqual(result["plan_type"], "free")

    def test_promo_parser_handles_eligibility_and_redemption(self):
        eligible = classify_promo_response({"state": "eligible", "eligible": True})
        self.assertEqual(eligible["status"], "eligible")
        self.assertTrue(eligible["eligible"])
        redeemed = classify_promo_response({
            "state": "redeemed",
            "eligible": False,
            "redemption": {"redeemed_by_user": True},
        })
        self.assertEqual(redeemed["status"], "not_eligible")
        self.assertTrue(redeemed["redeemed_by_user"])

    def test_promo_request_uses_coupon_query_and_skips_non_free(self):
        calls = []

        def getter(_session, url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse(200, {"state": "eligible", "eligible": True})

        result = check_promo_token(self.token, session=object(), session_get=getter)
        self.assertEqual(result["status"], "eligible")
        self.assertIn(PROMO_URL, calls[0][0])
        self.assertIn("coupon=plus-1-month-free", calls[0][0])
        self.assertEqual(calls[0][1]["headers"]["Authorization"], f"Bearer {self.token}")

        plus = jwt({"https://api.openai.com/auth": {"chatgpt_plan_type": "plus"}})
        skipped = check_promo_token(plus, session=object(), session_get=getter)
        self.assertEqual(skipped["status"], "skipped")
        self.assertEqual(len(calls), 1)

        # Plus accounts should still check team-* promo coupons (only plus-* is skipped)
        team_res = check_promo_token(plus, coupon=TEAM_COUPON, session=object(), session_get=getter)
        self.assertEqual(team_res["status"], "eligible")
        self.assertEqual(len(calls), 2)
        self.assertIn(f"coupon={TEAM_COUPON}", calls[1][0])

        # Existing Team accounts still skip team-* coupons
        team_tok = jwt({"https://api.openai.com/auth": {"chatgpt_plan_type": "team"}})
        team_skipped = check_promo_token(team_tok, coupon=TEAM_COUPON, session=object(), session_get=getter)
        self.assertEqual(team_skipped["status"], "skipped")
        self.assertEqual(len(calls), 2)

    def test_flattened_payload_is_session_json_safe(self):
        payload = build_check_payload(
            {"status": "available", "http_status": 200, "checked_at": "now", "fingerprint": "abc"},
            {"campaign_id": DEFAULT_COUPON, "status": "eligible", "eligible": True, "checked_at": "now"},
        )
        self.assertEqual(payload["me_check_status"], "available")
        self.assertEqual(payload["promo_check_status"], "eligible")
        json.dumps(payload)

    def test_promo_parser_recognizes_offline_state(self):
        offline = classify_promo_response({"coupon": TEAM_COUPON, "state": "offline"}, TEAM_COUPON)
        self.assertEqual(offline["status"], "offline")
        self.assertFalse(offline["eligible"])
        self.assertEqual(offline["state"], "offline")
        self.assertEqual(offline["error"], "")

    def test_token_is_expired_checks_jwt_exp(self):
        expired = jwt({"exp": 1000})
        valid = jwt({"exp": 9999999999})
        self.assertTrue(token_is_expired(""))
        self.assertTrue(token_is_expired(expired, now=2000))
        self.assertFalse(token_is_expired(valid, now=2000))

    def test_check_promos_and_v4_campaigns_bundle(self):
        calls = []

        def getter(_session, url, **kwargs):
            calls.append(url)
            if url == V4_CHECK_URL:
                return FakeResponse(200, {
                    "accounts": {
                        "acc-1": {
                            "account": {"plan_type": "free"},
                            "eligible_promo_campaigns": {
                                "team": {"id": TEAM_COUPON},
                                "go": {"id": "go-2-months-50-pct-off"},
                            },
                        }
                    }
                })
            if f"coupon={TEAM_COUPON}" in url:
                return FakeResponse(200, {"coupon": TEAM_COUPON, "state": "eligible"})
            return FakeResponse(200, {"coupon": DEFAULT_COUPON, "state": "not_eligible"})

        bundle = check_promos_token(
            self.token,
            (TEAM_COUPON, DEFAULT_COUPON),
            include_v4=True,
            session=object(),
            session_get=getter,
        )
        self.assertEqual(bundle["eligible_coupons"], [TEAM_COUPON])
        self.assertEqual(bundle["v4_campaigns"], [TEAM_COUPON, "go-2-months-50-pct-off"])
        self.assertEqual(bundle["primary"]["campaign_id"], TEAM_COUPON)
        payload = build_check_payload(
            {"status": "available", "http_status": 200, "checked_at": "now"},
            bundle["primary"],
            promos=bundle["results"],
            v4=bundle["v4"],
        )
        self.assertEqual(payload["promo_team_status"], "eligible")
        self.assertEqual(payload["promo_plus_status"], "not_eligible")
        self.assertEqual(payload["promo_eligible_coupons"], [TEAM_COUPON])
        self.assertIn("go-2-months-50-pct-off", payload["promo_v4_campaigns"])

    def test_check_v4_campaigns_detects_active_team_workspace_and_ignores_inactive(self):
        from adapters.token_checker import check_v4_campaigns

        # Active team workspace alongside personal free -> detected_account_type == "team"
        res_team = check_v4_campaigns(
            self.token,
            session=object(),
            session_get=lambda _s, _u, **_kw: FakeResponse(
                200,
                {
                    "accounts": {
                        "acc-personal": {
                            "account": {"account_id": "acc-personal", "plan_type": "free", "structure": "personal"},
                            "entitlement": {"has_active_subscription": False},
                        },
                        "acc-team": {
                            "account": {
                                "account_id": "acc-team",
                                "plan_type": "team",
                                "structure": "workspace",
                                "name": "Acme Team",
                                "is_deactivated": False,
                            },
                            "entitlement": {
                                "has_active_subscription": True,
                                "expires_at": "2027-01-16T00:00:00Z",
                            },
                        },
                    }
                },
            ),
        )
        self.assertEqual(res_team["detected_account_type"], "team")
        self.assertTrue(res_team["has_team_workspace"])
        self.assertEqual(len(res_team["team_workspaces"]), 1)
        self.assertEqual(res_team["team_workspaces"][0]["name"], "Acme Team")
        self.assertEqual(res_team["plan_types"], ["free", "team"])

        # Expired/deactivated team workspace must NOT be classified as active team
        res_inactive = check_v4_campaigns(
            self.token,
            session=object(),
            session_get=lambda _s, _u, **_kw: FakeResponse(
                200,
                {
                    "accounts": {
                        "acc-personal": {
                            "account": {"account_id": "acc-personal", "plan_type": "free", "structure": "personal"},
                        },
                        "acc-old-team": {
                            "account": {
                                "account_id": "acc-old-team",
                                "plan_type": "team",
                                "structure": "workspace",
                                "name": "Old Team",
                                "is_deactivated": False,
                            },
                            "entitlement": {"has_active_subscription": False},
                        },
                    }
                },
            ),
        )
        self.assertEqual(res_inactive["detected_account_type"], "free")
        self.assertFalse(res_inactive["has_team_workspace"])
        self.assertEqual(res_inactive["team_workspaces"], [])


if __name__ == "__main__":
    unittest.main()
