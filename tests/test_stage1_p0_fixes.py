"""Regression tests for Stage 1 (Batch A) critical fixes."""
from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.app_models import MailAccount
from adapters.hero_sms import (
    Activation,
    ActivationStatus,
    HeroSmsClient,
    HeroSmsConfig,
    HeroSmsLowBalanceError,
    HeroSmsPhoneProvider,
    _DelayedCancelQueue,
)
from engines.register_worker_pkg.phone_verify import PhoneVerifyMixin
from engines.register_worker_pkg.signup_and_readiness import SignupAndReadinessMixin
from core.task_control import TaskCancelledError
from workbench.api.context import WorkbenchRuntime
from workbench.protocol import iq_check, rt_auth, token_promo


def _make_jwt(exp: int) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"RS256"}').decode("ascii").rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode("utf-8")).decode("ascii").rstrip("=")
    return f"{hdr}.{body}.sig"


class Stage1HeroSmsFixesTests(unittest.TestCase):
    def test_phone_verify_loop_stops_immediately_on_cancel_and_cancels_number(self):
        stop_ev = threading.Event()
        acquired: list[str] = []
        cancelled: list[str] = []

        class DummyWorker(PhoneVerifyMixin):
            def __init__(self):
                self.phone_provider = object()
                self.stop_event = stop_ev
                self.active_register_phone = None
                self.log = lambda _m: None

            def _acquire_phone_activation(self, _provider):
                act = SimpleNamespace(activation_id=f"a-{len(acquired)+1}", number="+15550001111")
                acquired.append(act.activation_id)
                return act

            def _select_phone_country(self, _page, _dial):
                return True

            def _fill_register_phone_number(self, _page, _local):
                pass

            def _select_sms_delivery_method(self, _page):
                return True

            def _sync_register_phone_number(self, _page, _full):
                return True

            def _send_register_phone_code_api(self, _page, _full):
                return True

            def _wait_phone_activation_code(self, _provider, _act, timeout=90):
                stop_ev.set()
                return None

            def _cancel_phone_activation(self, _provider, act):
                cancelled.append(act.activation_id)

            def _finish_phone_activation(self, _provider, _act):
                pass

        worker = DummyWorker()
        page = MagicMock()
        page.url = "https://auth.openai.com/add-phone"
        with self.assertRaises(TaskCancelledError):
            worker._handle_phone_continue_if_visible(page)
        self.assertEqual(acquired, ["a-1"])
        self.assertEqual(cancelled, ["a-1"])

    def test_add_phone_via_api_cancels_activation_on_failure(self):
        cancelled: list[str] = []

        class DummyProvider:
            def next(self):
                return SimpleNamespace(activation_id="api-act-1", number="+15550002222")

        class DummySignup(SignupAndReadinessMixin):
            def __init__(self):
                self.phone_provider = DummyProvider()
                self.stop_event = threading.Event()
                self.active_register_phone = None
                self.log = lambda _m: None

            def _auth_api(self, *_args, **_kwargs):
                return {"ok": False}

            def _cancel_phone_activation(self, _provider, act):
                cancelled.append(act.activation_id)

            def _finish_phone_activation(self, _provider, _act):
                pass

        worker = DummySignup()
        ok = worker._handle_add_phone_via_api(MagicMock())
        self.assertFalse(ok)
        self.assertEqual(cancelled, ["api-act-1"])

    def test_herosms_provider_force_refreshes_balance_and_cancels_previous_activation(self):
        cfg = HeroSmsConfig(api_key="test-key", min_balance=2.0, auto_lowest_price=False, prefer_country_lowest_tier=False)
        client = HeroSmsClient(cfg, log_func=lambda _m: None)
        balance_calls = []
        cancelled_ids = []

        def fake_get_balance(*, force_refresh=False):
            balance_calls.append(force_refresh)
            return 5.0 if len(balance_calls) == 1 else 1.0

        act1 = Activation("act-1", "+15551111111", "dr", 187, 0.1, ActivationStatus.WAIT_CODE, time.time() - 200)
        client.get_balance = fake_get_balance
        client.get_number_v2 = lambda **_kw: act1
        client.cancel_activation = lambda aid, **_kw: cancelled_ids.append(aid) or True

        provider = HeroSmsPhoneProvider(cfg, log_func=lambda _m: None, client=client)
        num1 = provider.get_phone_number()
        self.assertEqual(num1, "+15551111111")
        self.assertEqual(balance_calls, [True])

        # Second call hits low balance protection with force_refresh=True
        with self.assertRaises(HeroSmsLowBalanceError):
            provider.get_phone_number()
        self.assertEqual(balance_calls, [True, True])

        # If balance recovers and previous activation was still active, it must be cancelled before overwriting
        client.get_balance = lambda *, force_refresh=False: 5.0
        act2 = Activation("act-2", "+15552222222", "dr", 187, 0.1, ActivationStatus.WAIT_CODE, time.time())
        client.get_number_v2 = lambda **_kw: act2
        num2 = provider.get_phone_number()
        self.assertEqual(num2, "+15552222222")
        self.assertEqual(cancelled_ids, ["act-1"])

    def test_delayed_cancel_queue_persists_and_restores_across_restart(self):
        with tempfile.TemporaryDirectory() as td:
            persist_file = Path(td) / "pending_cancels.json"
            q1 = _DelayedCancelQueue(persist_path=persist_file)
            cfg = HeroSmsConfig(api_key="persist-key", base_url="https://hero-sms.com/stubs/handler_api.php")
            client1 = HeroSmsClient(cfg, log_func=lambda _m: None)
            retry_at = time.time() + 120.0
            q1.enqueue(client1, "act-persist-99", retry_at)
            self.assertTrue(persist_file.exists())

            q2 = _DelayedCancelQueue(persist_path=persist_file)
            fake_client = MagicMock()
            fake_client.config = cfg
            fake_client._attempt_cancel_once.return_value = (True, False, "ACCESS_CANCEL")
            restored = q2.restore_from_disk(client_factory=lambda _u, _k: fake_client)
            self.assertEqual(restored, 1)
            self.assertIn("act-persist-99", q2.pending_ids())
            self.assertEqual(q2.process_due_now(now=retry_at + 1.0), 1)
            self.assertFalse(persist_file.exists())


class Stage1RetryAndRtFixesTests(unittest.TestCase):
    def test_retry_failed_task_blocks_redacted_config_unless_overridden(self):
        with tempfile.TemporaryDirectory() as td:
            rt = WorkbenchRuntime(db_path=Path(td) / "wb.db", auto_migrate_legacy=False)
            try:
                task_id = rt.tasks.create_task(
                    "password_update",
                    ["u@example.test"],
                    config={"new_password": "RealStrongPassword123!", "local_proxy": "http://user:pass@1.2.3.4:8080"},
                )
                rt.tasks.update_task_item(task_id, "u@example.test", status="failed", message="boom")

                with self.assertRaisesRegex(ValueError, "脱敏"):
                    rt.engine.retry_failed_task(task_id)

                with patch.object(rt.engine, "submit_task", return_value={"task_id": "new-task"}) as mock_submit:
                    res = rt.engine.retry_failed_task(
                        task_id,
                        config_overrides={
                            "new_password": "FreshPassword456!",
                            "local_proxy": "http://u2:p2@5.6.7.8:8080",
                        },
                    )
                self.assertEqual(res["task_id"], "new-task")
                called_cfg = mock_submit.call_args.kwargs["config"]
                self.assertEqual(called_cfg["new_password"], "FreshPassword456!")
                self.assertEqual(called_cfg["local_proxy"], "http://u2:p2@5.6.7.8:8080")
            finally:
                rt.close()

    def test_rt_refresh_does_not_replay_second_endpoint_on_timeout_and_sets_jwt_exp(self):
        called_endpoints: list[str] = []

        class TimeoutHttp:
            def post(self, url, **_kw):
                called_endpoints.append(url)
                raise TimeoutError("Read timed out")

            def close(self):
                pass

        with self.assertRaises(rt_auth.RtRefreshError):
            rt_auth.refresh_access_token_via_rt(
                "rt_single_use_1234567890",
                email="a@example.test",
                session_factory=lambda *_a, **_kw: TimeoutHttp(),
            )
        # Must NOT replay the same single-use RT to the second endpoint on uncertain timeout
        self.assertEqual(len(called_endpoints), 1)

        # Fallback IS allowed on explicit 404
        called_endpoints.clear()
        expected_exp = int(time.time()) + 3600
        jwt_tok = _make_jwt(expected_exp)

        class FallbackHttp:
            def post(self, url, **_kw):
                called_endpoints.append(url)
                if len(called_endpoints) == 1:
                    return SimpleNamespace(status_code=404, json=lambda: {"detail": "Not Found"}, text="Not Found")
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {"access_token": jwt_tok, "refresh_token": "rt_rotated_999", "expires_in": 3600},
                    text="",
                )

            def close(self):
                pass

        out = rt_auth.refresh_access_token_via_rt(
            "rt_old_1234567890",
            email="a@example.test",
            session_factory=lambda *_a, **_kw: FallbackHttp(),
        )
        self.assertEqual(len(called_endpoints), 2)
        self.assertEqual(out["token_exp"], expected_exp)
        self.assertEqual(out["refresh_token"], "rt_rotated_999")

    def test_iq_and_token_promo_preserve_rotated_rt_even_if_callback_raises(self):
        expected_exp = int(time.time()) + 7200
        jwt_tok = _make_jwt(expected_exp)
        acct = MailAccount(email="rt@example.test", password="pw", client_id="", refresh_token="", raw="", openai_rt="rt_old_abcdef")

        def failing_save(_new_rt: str) -> None:
            raise RuntimeError("db busy")

        fake_rt_res = {
            "access_token": jwt_tok,
            "refresh_token": "rt_new_preserved_xyz",
            "token_exp": expected_exp,
        }

        with (
            patch.object(token_promo, "refresh_access_token_via_rt", return_value=fake_rt_res),
            patch.object(
                token_promo,
                "check_account_liveness",
                return_value={
                    "status": "alive",
                    "http_status": 200,
                    "message": "ok",
                    "account_type": "plus",
                    "plan_type": "plus",
                    "plan_exp": "",
                    "deactivated": False,
                },
            ),
        ):
            res = token_promo.check_liveness_for_account(
                acct,
                {"access_token": ""},
                use_rt_refresh=True,
                on_rt_rotated=failing_save,
            )
        self.assertEqual(res["rotated_rt"], "rt_new_preserved_xyz")
        self.assertEqual(res["refreshed_session"]["openai_rt"], "rt_new_preserved_xyz")
        self.assertEqual(res["refreshed_session"]["token_exp"], expected_exp)


if __name__ == "__main__":
    unittest.main()
