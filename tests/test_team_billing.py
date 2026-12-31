"""Unit tests for pure-HTTP Team Billing Portal card lifecycle, seat expansion, and auto-removal guarantees."""
from __future__ import annotations

import html
import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from workbench.protocol.card_utils import CardPayload
from workbench.protocol.team_billing import (
    bind_owner_payment_card,
    compute_updated_seat_quantities,
    expand_owner_team_seats,
    list_owner_payment_methods,
    parse_portal_preloaded_json,
    preview_owner_seat_expansion,
    remove_owner_payment_method,
)
from workbench.services.team_pull_billing_service import (
    TeamPullFullJobManager,
    list_saved_payment_cards_masked,
    resolve_card_payload,
)


class _FakeResponse:
    def __init__(self, status_code: int, body: object = None, text: str = "") -> None:
        self.status_code = status_code
        self._body = body
        if text:
            self.text = text
        elif body is not None:
            self.text = json.dumps(body, ensure_ascii=False)
        else:
            self.text = ""

    def json(self):
        if self._body is not None:
            return self._body
        return json.loads(self.text)


class _FakePortalSession:
    """Scripted HTTP session covering ChatGPT backend-api, pay.openai.com portal, and api.stripe.com."""

    def __init__(self, *, confirm_status: str = "succeeded", card_removed_after_detach: bool = True) -> None:
        self.headers = {"User-Agent": "Mozilla/5.0 Chrome/146.0.0.0"}
        self.calls: list[tuple[str, str, dict]] = []
        self.confirm_status = confirm_status
        self.card_removed_after_detach = card_removed_after_detach
        self.detached_pms: set[str] = set()
        self.default_pm = "pm_old_1111"
        self.sub_pm = "pm_old_1111"
        self.cards = [
            {"id": "pm_old_1111", "type": "card", "card": {"brand": "visa", "last4": "1111", "exp_month": 5, "exp_year": 2030}},
        ]
        self.seats_default = 5
        self.seats_prolite = 0

    def get(self, url: str, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if "/backend-api/payments/customer_portal" in url:
            return _FakeResponse(200, {"url": "https://pay.openai.com/p/session?secret=live_test"})
        if url.startswith("https://pay.openai.com/p/session"):
            pre = {
                "portal_session_id": "bps_test_123",
                "session_api_key": "ek_live_test_abc",
                "publishable_key": "pk_live_test_123",
                "current_version": "2025-06-30.basil",
                "return_url": "https://chatgpt.com/admin/billing",
            }
            escaped = html.escape(json.dumps(pre))
            return _FakeResponse(200, text=f'<html><script id="preloaded_json">{escaped}</script></html>')
        if "/exp/customer" in url:
            return _FakeResponse(200, {"id": "cus_test_1", "email": "owner@example.com"})
        if "/exp/subscriptions" in url:
            return _FakeResponse(200, {"data": [{"id": "sub_test_1", "payment_instrument": {"id": self.sub_pm}}]})
        if "/exp/payment_instrument_options" in url:
            return _FakeResponse(200, {"data": []})
        if "/v1/billing_portal/sessions/bps_test_123" in url:
            return _FakeResponse(200, {"id": "bps_test_123", "site_key": ""})
        if "/backend-api/payments/payment_methods" in url:
            visible = [c for c in self.cards if (not self.card_removed_after_detach or c["id"] not in self.detached_pms)]
            return _FakeResponse(
                200,
                {
                    "payment_methods": visible,
                    "default_payment_method_id": self.default_pm,
                    "default_payment_methods": {"subscription": self.sub_pm},
                },
            )
        if "/backend-api/subscriptions" in url:
            return _FakeResponse(
                200,
                {
                    "id": "sub_uuid_1",
                    "plan_type": "team",
                    "is_active": True,
                    "is_delinquent": False,
                    "billing_currency": "USD",
                    "active_until": "2027-01-28T00:00:00+00:00",
                    "seats_in_use": 5,
                    "seats_entitled": self.seats_default + self.seats_prolite,
                    "seat_capacity": [
                        {"type": "default", "paid": self.seats_default},
                        {"type": "prolite", "paid": self.seats_prolite},
                    ],
                },
            )
        return _FakeResponse(404, {"error": "not_found"})

    def post(self, url: str, **kwargs):
        self.calls.append(("POST", url, kwargs))
        data = kwargs.get("data")
        if "m.stripe.com" in url:
            return _FakeResponse(200, {"guid": "g1", "muid": "m1", "sid": "s1"})
        if "/exp/setup_intents" in url and not url.endswith("/confirm"):
            return _FakeResponse(200, {"id": "seti_test_1", "client_secret": "seti_test_1_secret_xyz"})
        if url.endswith("/v1/payment_methods"):
            last4 = str(data.get("card[number]", "4242"))[-4:]
            pm_id = f"pm_new_{last4}"
            return _FakeResponse(
                200,
                {"id": pm_id, "card": {"brand": "mastercard", "last4": last4, "exp_month": 8, "exp_year": 2030}},
            )
        if url.endswith("/confirm"):
            pm_id = str(data.get("payment_method") or "pm_new_4242")
            if self.confirm_status == "requires_action":
                return _FakeResponse(
                    200,
                    {
                        "id": "seti_test_1",
                        "status": "requires_action",
                        "next_action": {"redirect_to_url": {"url": "https://hooks.stripe.com/3ds"}},
                    },
                )
            if not any(c["id"] == pm_id for c in self.cards):
                self.cards.append(
                    {"id": pm_id, "type": "card", "card": {"brand": "mastercard", "last4": pm_id[-4:], "exp_month": 8, "exp_year": 2030}}
                )
            return _FakeResponse(200, {"id": "seti_test_1", "status": self.confirm_status, "payment_method": pm_id})
        if "/set_allow_redisplay" in url:
            return _FakeResponse(200, {"id": "ok"})
        if "/set_customer_default_payment_instrument" in url:
            self.default_pm = str(data.get("payment_method") or self.default_pm)
            return _FakeResponse(200, {"id": self.default_pm})
        if "/update_payment_method" in url:
            self.sub_pm = str(data.get("payment_method") or self.sub_pm)
            return _FakeResponse(200, {"id": "sub_test_1"})
        if url.endswith("/detach"):
            pm_id = url.split("/payment_instruments/", 1)[1].split("/detach", 1)[0]
            self.detached_pms.add(pm_id)
            return _FakeResponse(200, {"id": pm_id})
        if url.endswith("/backend-api/subscriptions/update/preview"):
            payload = json.loads(data)
            target_map = {x["seat_type"]: x["quantity"] for x in payload["updated_seat_quantities"]}
            diff_std = max(0, target_map.get("default", 0) - self.seats_default)
            diff_pro = max(0, target_map.get("prolite", 0) - self.seats_prolite)
            due_cents = diff_std * 200 + diff_pro * 350
            cur_card = next((c for c in self.cards if c["id"] == self.sub_pm), self.cards[0])
            return _FakeResponse(
                200,
                {
                    "amount_due": {"amount": due_cents, "tax_amount": 0},
                    "currency": getattr(self, "preview_currency", "usd"),
                    "default_payment_method": {
                        "card_brand": cur_card["card"]["brand"],
                        "card_last4": cur_card["card"]["last4"],
                    },
                    "change_effective_at": "now",
                },
            )
        if url.endswith("/backend-api/subscriptions/update"):
            payload = json.loads(data)
            for x in payload["updated_seat_quantities"]:
                if x["seat_type"] == "default":
                    self.seats_default = int(x["quantity"])
                elif x["seat_type"] == "prolite":
                    self.seats_prolite = int(x["quantity"])
            return _FakeResponse(200, {"status": "succeeded"})
        return _FakeResponse(404, {"error": "not_found"})


class TestTeamBillingProtocol(unittest.TestCase):
    def test_parse_portal_preloaded_json_unescapes_html(self) -> None:
        raw = json.dumps(
            {
                "portal_session_id": "bps_abc",
                "session_api_key": "ek_live_xyz",
                "publishable_key": "pk_live_999",
                "current_version": "2025-06-30.basil",
            }
        )
        page = f'<script type="application/json" id="preloaded_json">{html.escape(raw)}</script>'
        parsed = parse_portal_preloaded_json(page)
        self.assertEqual(parsed["portal_session_id"], "bps_abc")
        self.assertEqual(parsed["session_api_key"], "ek_live_xyz")
        self.assertEqual(parsed["publishable_key"], "pk_live_999")
        self.assertEqual(parsed["stripe_version"], "2025-06-30.basil")

    def test_compute_updated_seat_quantities_all_modes(self) -> None:
        cap = [{"type": "default", "paid": 5}, {"type": "prolite", "paid": 2}]
        upd1, _b1, a1 = compute_updated_seat_quantities(cap, "add_standard", 3)
        self.assertEqual(a1, {"default": 8, "prolite": 2})
        self.assertEqual(upd1, [{"seat_type": "default", "quantity": 8}, {"seat_type": "prolite", "quantity": 2}])

        _upd2, _b2, a2 = compute_updated_seat_quantities(cap, "add_premium", 8)
        self.assertEqual(a2, {"default": 5, "prolite": 10})

        _upd3, _b3, a3 = compute_updated_seat_quantities(cap, "upgrade_premium", 3)
        self.assertEqual(a3, {"default": 2, "prolite": 5})

        with self.assertRaises(ValueError):
            compute_updated_seat_quantities(cap, "upgrade_premium", 6)

    def test_bind_expand_and_remove_full_protocol_cycle(self) -> None:
        sess = _FakePortalSession()
        card = CardPayload(number="5555555555554444", exp_month="08", exp_year="2030", cvc="123", name="Test User")

        # 1. List cards initially
        init_list = list_owner_payment_methods("tok_1", "ws_1", session=sess)
        self.assertTrue(init_list["ok"])
        self.assertEqual(len(init_list["cards"]), 1)
        self.assertEqual(init_list["cards"][0]["last4"], "1111")

        # 2. Bind new card & set as both customer & subscription default
        bind_res = bind_owner_payment_card("tok_1", "ws_1", card, owner_email="owner@example.com", session=sess)
        self.assertTrue(bind_res["ok"])
        self.assertEqual(bind_res["pm_id"], "pm_new_4444")
        self.assertEqual(bind_res["previous_default_pm_id"], "pm_old_1111")
        self.assertTrue(bind_res["set_default_ok"])
        self.assertEqual(sess.default_pm, "pm_new_4444")
        self.assertEqual(sess.sub_pm, "pm_new_4444")

        # 3. Preview seat expansion shows newly bound card ****4444
        prev = preview_owner_seat_expansion("tok_1", "ws_1", mode="add_premium", seat_delta=2, session=sess)
        self.assertTrue(prev["ok"])
        self.assertEqual(prev["default_payment_method"]["card_last4"], "4444")
        self.assertEqual(prev["amount_due_major"], 7.0)

        # 4. Guardrail: reject when expected_card_last4 mismatches
        bad_card_exp = expand_owner_team_seats(
            "tok_1", "ws_1", mode="add_premium", seat_delta=2, expected_card_last4="9999", session=sess
        )
        self.assertFalse(bad_card_exp["ok"])
        self.assertIn("防误扣保护", bad_card_exp["error"])

        # 5. Guardrail: reject when preview exceeds max_charge_usd
        over_cap = expand_owner_team_seats(
            "tok_1", "ws_1", mode="add_premium", seat_delta=2, expected_card_last4="4444", max_charge_usd=5.0, session=sess
        )
        self.assertFalse(over_cap["ok"])
        self.assertIn("金额保护", over_cap["error"])

        # 6. Commit seat expansion
        exp_ok = expand_owner_team_seats(
            "tok_1", "ws_1", mode="add_premium", seat_delta=2, expected_card_last4="4444", max_charge_usd=10.0, session=sess
        )
        self.assertTrue(exp_ok["ok"])
        self.assertEqual(exp_ok["seats_entitled"], 7)

        # 7. Remove payment card & restore previous default card
        rem_res = remove_owner_payment_method(
            "tok_1", "ws_1", "pm_new_4444", restore_default_pm_id="pm_old_1111", session=sess
        )
        self.assertTrue(rem_res["ok"])
        self.assertTrue(rem_res["verified_absent"])
        self.assertEqual(rem_res["restored_default_pm_id"], "pm_old_1111")
        self.assertEqual(sess.default_pm, "pm_old_1111")
        self.assertEqual(sess.sub_pm, "pm_old_1111")
        self.assertEqual(len(rem_res["remaining_cards"]), 1)

    def test_bind_detects_3ds_requires_action(self) -> None:
        sess = _FakePortalSession(confirm_status="requires_action")
        card = CardPayload(number="5555555555554444", exp_month="08", exp_year="2030", cvc="123")
        res = bind_owner_payment_card("tok_1", "ws_1", card, session=sess)
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("requires_3ds"))
        self.assertEqual(res.get("next_action_url"), "https://hooks.stripe.com/3ds")

    def test_expand_seats_non_usd_blocked_by_max_charge_usd(self) -> None:
        sess = _FakePortalSession()
        sess.preview_currency = "eur"
        res = expand_owner_team_seats(
            "tok_1", "ws_1", mode="add_premium", seat_delta=2, max_charge_usd=10.0, session=sess
        )
        self.assertFalse(res["ok"])
        self.assertIn("EUR", res["error"])
        # Ensure the real commit endpoint was never called
        commit_calls = [c for c in sess.calls if c[0] == "POST" and c[1].endswith("/backend-api/subscriptions/update")]
        self.assertEqual(commit_calls, [])

        # Zero-decimal currency (e.g. VND) should not be divided by 100
        sess.preview_currency = "vnd"
        prev = preview_owner_seat_expansion("tok_1", "ws_1", mode="add_premium", seat_delta=2, session=sess)
        self.assertTrue(prev["ok"])
        self.assertEqual(prev["amount_due_major"], 700.0)


class TestFullPullAutoCardRemovalGuarantee(unittest.TestCase):
    def _make_rt(self):
        rt = SimpleNamespace()
        rt.settings = SimpleNamespace(
            get_all=lambda: {},
            list_payment_cards=lambda: [
                {"card": "5555555555554444", "exp_month": "08", "exp_year": "2030", "cvc": "123", "label": "扣款卡A"}
            ],
        )
        rt.proxies = SimpleNamespace(local_proxy=lambda _x="": "")
        rt.logs = SimpleNamespace(add=MagicMock())
        rt.accounts = SimpleNamespace(get_account=lambda em: SimpleNamespace(email=em))
        rt.tasks = SimpleNamespace(
            get_task=lambda tid: {"task_id": tid, "status": "completed", "total": 1, "succeeded": 1, "failed": 0, "cancelled": 0}
        )
        rt.engine = SimpleNamespace(submit_task=lambda kind, emails, config=None: {"task_id": "tj-1"})
        return rt

    def test_saved_cards_masked_and_resolve(self) -> None:
        rt = self._make_rt()
        masked = list_saved_payment_cards_masked(rt)
        self.assertEqual(len(masked), 1)
        self.assertEqual(masked[0]["last4"], "4444")
        self.assertNotIn("5555555555554444", json.dumps(masked))
        cp = resolve_card_payload(rt, saved_card_id=masked[0]["card_id"])
        self.assertEqual(cp.last4, "4444")

    def test_finally_removes_card_even_when_seat_expansion_fails(self) -> None:
        rt = self._make_rt()
        removed_calls: list[tuple[str, str]] = []

        def fake_bind(*args, **kwargs):
            return {"ok": True, "pm_id": "pm_temp_4444", "previous_default_pm_id": "pm_base_1111"}

        def fake_expand(*args, **kwargs):
            return {"ok": False, "error": "simulated_card_charge_error"}

        def fake_remove(tok, ws_id, pm_id, *, restore_default_pm_id="", **kwargs):
            removed_calls.append((pm_id, restore_default_pm_id))
            return {"ok": True, "verified_absent": True, "remaining_cards": []}

        mgr = TeamPullFullJobManager(
            bind_fn=fake_bind,
            expand_fn=fake_expand,
            remove_fn=fake_remove,
            poll_interval_s=0.05,
        )
        card = CardPayload(number="5555555555554444", exp_month="08", exp_year="2030", cvc="123")
        with patch(
            "workbench.services.team_pull_billing_service.resolve_owner_workspace",
            return_value=(None, {}, "tok_1", "", "ws_1", "MyTeam", None),
        ):
            job = mgr.start_job(
                rt,
                "owner@example.com",
                card=card,
                use_clean_us_ip=False,
                expand_seats=True,
                seat_delta=2,
                emails=["sub1@example.com"],
                auto_remove_card=True,
                run_sync=True,
            )

        self.assertEqual(job["status"], "failed")
        self.assertIn("simulated_card_charge_error", job["error"])
        self.assertEqual(removed_calls, [("pm_temp_4444", "pm_base_1111")])
        self.assertTrue(job["card_removed"])
        self.assertTrue(job["card_removal_verified"])

    def test_full_pull_happy_path_and_retry_card_removal(self) -> None:
        rt = self._make_rt()
        attempts = {"n": 0}

        def fake_bind(*args, **kwargs):
            return {"ok": True, "pm_id": "pm_temp_4444", "previous_default_pm_id": "pm_base_1111"}

        def fake_expand(*args, **kwargs):
            return {"ok": True, "seats_entitled": 7, "amount_due_major": 3.5}

        def fake_invite(*args, **kwargs):
            return {"ok": True, "invited": ["sub1@example.com"], "failed": []}

        def fake_remove(*args, **kwargs):
            attempts["n"] += 1
            if attempts["n"] < 2:
                return {"ok": False, "error": "transient_network"}
            return {"ok": True, "verified_absent": True, "remaining_cards": []}

        mgr = TeamPullFullJobManager(
            bind_fn=fake_bind,
            expand_fn=fake_expand,
            invite_fn=fake_invite,
            remove_fn=fake_remove,
            poll_interval_s=0.05,
        )
        card = CardPayload(number="5555555555554444", exp_month="08", exp_year="2030", cvc="123")
        with (
            patch(
                "workbench.services.team_pull_billing_service.resolve_owner_workspace",
                return_value=(None, {}, "tok_1", "", "ws_1", "MyTeam", None),
            ),
            patch("workbench.services.team_pull_billing_service.time.sleep", return_value=None),
            patch("workbench.services.team_pull_billing_service.AccountSyncService") as mock_sync,
        ):
            mock_sync.return_value.refresh_team_seat_stats.return_value = {}
            job = mgr.start_job(
                rt,
                "owner@example.com",
                card=card,
                use_clean_us_ip=False,
                expand_seats=True,
                seat_delta=2,
                emails=["sub1@example.com"],
                auto_join=True,
                auto_remove_card=True,
                run_sync=True,
            )

        self.assertEqual(job["status"], "completed")
        self.assertEqual(attempts["n"], 2)
        self.assertTrue(job["card_removed"])
        self.assertTrue(job["card_removal_verified"])
        self.assertEqual(job["invited"], ["sub1@example.com"])
        self.assertEqual(job["join_task_id"], "tj-1")


if __name__ == "__main__":
    unittest.main()
