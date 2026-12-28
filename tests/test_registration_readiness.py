from __future__ import annotations

import json
import types
import unittest
from unittest.mock import patch

from core.app_models import MailAccount
from adapters.proxy_core import ProxyConfig
from engines.register_worker import OpenAIRegisterPayLinkWorker, RegistrationReadinessError


class RegistrationReadinessTests(unittest.TestCase):
    def _worker(self):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.account = MailAccount("fixture@example.test", "", "", "", "")
        worker.register_proxy = ProxyConfig()
        worker.log_messages = []
        worker.log = worker.log_messages.append
        worker._registration_network_evidence = {
            "callback_observed": True,
            "session_observed": True,
            "sentinel_prepare_observed": True,
            "sentinel_finalize_observed": False,
            "account_probe_paths": [],
        }
        worker._registration_stage = "about_you_submitted"
        return worker

    def test_finalize_requires_session_then_authoritative_probe_before_pool_ready(self):
        worker = self._worker()
        stages = []
        worker._record_registration_stage = lambda stage, **metadata: stages.append((stage, metadata))
        worker._fetch_chatgpt_session_via_requests = lambda _context: ("ACCESS_TOKEN", {"accessToken": "ACCESS_TOKEN"})
        worker._probe_registration_account = lambda _context, _token, _page=None: {
            "ready": True,
            "authoritative_path": "/backend-api/accounts/optimized/check",
            "status": 200,
            "attempt": 1,
            "channel": "page",
            "responses": [],
        }
        page = types.SimpleNamespace(
            url="https://chatgpt.com/",
            context=types.SimpleNamespace(pages=[]),
        )

        result = worker._finalize_registration_readiness(page, object())

        self.assertTrue(result["readiness"]["ready"])
        self.assertEqual(
            [stage for stage, _metadata in stages],
            ["callback_observed", "session_confirmed", "account_probes_confirmed"],
        )
        self.assertEqual(result["readiness"]["stage"], "account_probes_confirmed")
        self.assertTrue(result["readiness"]["sentinel_prepare_observed"])
        self.assertFalse(result["readiness"]["sentinel_finalize_observed"])

    def test_probe_failure_never_reaches_pool_ready(self):
        worker = self._worker()
        stages = []
        worker._record_registration_stage = lambda stage, **metadata: stages.append(stage)
        worker._fetch_chatgpt_session_via_requests = lambda _context: ("ACCESS_TOKEN", {"accessToken": "ACCESS_TOKEN"})
        worker._probe_registration_account = lambda _context, _token, _page=None: (_ for _ in ()).throw(
            RegistrationReadinessError("probe failed")
        )
        page = types.SimpleNamespace(
            url="https://chatgpt.com/",
            context=types.SimpleNamespace(pages=[]),
        )

        with self.assertRaisesRegex(RegistrationReadinessError, "probe failed"):
            worker._finalize_registration_readiness(page, object())

        self.assertNotIn("pool_ready", stages)

    def test_second_account_probe_can_authoritatively_confirm_registration(self):
        worker = self._worker()

        class FakeResponse:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                if self._payload is None:
                    raise ValueError("not json")
                return self._payload

        class FakeSession:
            def __init__(self):
                self.proxies = {}
                self.cookies = types.SimpleNamespace(update=lambda _values: None)
                self.calls = []

            def get(self, url, **_kwargs):
                self.calls.append(url)
                if "optimized/check" in url:
                    return FakeResponse(404, {"detail": "not ready"})
                return FakeResponse(200, {"accounts": []})

        fake_session = FakeSession()
        context = types.SimpleNamespace(cookies=lambda: [])

        with patch("requests.Session", return_value=fake_session):
            result = worker._probe_registration_account(context, "ACCESS_TOKEN")

        self.assertTrue(result["ready"])
        self.assertEqual(result["authoritative_path"], "/backend-api/accounts/check/v4-2023-04-27")
        self.assertEqual(len(fake_session.calls), 2)
        # 上下文里没有 ChatGPT 页面时不冒进：老实回退 requests 通道
        self.assertEqual(result["channel"], "requests")

    def test_extract_session_reuses_readiness_result_and_exports_gate_evidence(self):
        worker = self._worker()
        worker._fetch_chatgpt_session_via_requests = lambda _context: (_ for _ in ()).throw(
            AssertionError("session must not be fetched twice")
        )
        worker._check_session_trial_eligibility = lambda _token, _state: {
            "trial_check_status": "eligible",
            "trial_check_eligible": True,
        }
        stages = []
        worker._record_registration_stage = lambda stage, **_metadata: stages.append(stage)
        context = types.SimpleNamespace(
            storage_state=lambda: {"cookies": []},
            pages=[],
        )
        readiness = {
            "access_token": "ACCESS_TOKEN",
            "session": {"accessToken": "ACCESS_TOKEN"},
            "readiness": {"ready": True, "stage": "pool_ready"},
        }

        result = worker._extract_session_info(context, readiness)

        self.assertEqual(result["access_token"], "ACCESS_TOKEN")
        self.assertEqual(result["registration_readiness"]["stage"], "pool_ready")
        self.assertEqual(stages, ["pool_ready"])
        self.assertEqual(json.loads(result["session_json"])["accessToken"], "ACCESS_TOKEN")

    def test_rebind_session_snapshot_skips_trial_eligibility_check(self):
        worker = self._worker()
        worker._fetch_chatgpt_session_via_requests = lambda _context: (
            "ACCESS_TOKEN",
            {"accessToken": "ACCESS_TOKEN", "user": {"email": "new@example.test"}},
        )
        context = types.SimpleNamespace(
            storage_state=lambda: {"cookies": []},
            pages=[],
        )

        result = worker._extract_session_info(context, check_trial_eligibility=False)

        self.assertEqual(result["access_token"], "ACCESS_TOKEN")
        self.assertNotIn("trial_check_status", result)


class RegistrationProfileStabilityTests(unittest.TestCase):
    def test_about_you_retries_reuse_the_same_profile(self):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.log = lambda _message: None
        worker._registration_profile = None
        filled = []
        worker._wait_for_about_you_inputs = lambda _page: None
        worker._fill_about_you_inputs = lambda _page, name, birthdate, birth_year, age: filled.append(
            (name, birthdate, birth_year, age)
        )
        worker._submit_about_you = lambda _page: True

        with patch(
            "engines.register_worker.random_profile",
            side_effect=[("Name One", "1995-01-02"), ("Name Two", "1996-03-04")],
        ) as generator:
            with patch("engines.register_worker.time.sleep", return_value=None):
                worker._fill_about_you(object())
                worker._fill_about_you(object())

        self.assertEqual(generator.call_count, 1)
        self.assertEqual(filled[0], filled[1])


if __name__ == "__main__":
    unittest.main()
