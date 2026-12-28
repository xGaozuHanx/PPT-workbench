from __future__ import annotations

import unittest

from adapters.account_liveness import check_account_liveness


class FakeResponse:
    def __init__(self, status_code: int, payload=None, text: str = ""):
        self.status_code = status_code
        self.payload = payload
        self.text = text

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class AccountLivenessTests(unittest.TestCase):
    @staticmethod
    def factory(_token, _proxy_url, _storage_state):
        return object()

    def test_authoritative_200_json_is_alive(self):
        result = check_account_liveness(
            "access-token",
            probe_paths=("/backend-api/me",),
            session_factory=self.factory,
            session_get=lambda *_args, **_kwargs: FakeResponse(200, {"id": "user"}),
        )

        self.assertEqual(result["status"], "alive")
        self.assertEqual(result["reason"], "authoritative_json")
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["probe_path"], "/backend-api/me")

    def test_cookie_refresh_uses_new_access_token(self):
        used_tokens = []

        def factory(token, _proxy_url, _storage_state):
            used_tokens.append(token)
            return object()

        result = check_account_liveness(
            "old-token",
            {"cookies": [{"name": "session", "value": "fixture"}]},
            probe_paths=("/backend-api/models",),
            refresh_access_token_fn=lambda *_args: {"access_token": "new-token", "session_json": "{}"},
            session_factory=factory,
            session_get=lambda *_args, **_kwargs: FakeResponse(200, []),
        )

        self.assertEqual(result["status"], "alive")
        self.assertTrue(result["session_refreshed"])
        self.assertEqual(result["access_token"], "new-token")
        self.assertEqual(used_tokens, ["new-token"])

    def test_cookie_refresh_failure_falls_back_to_existing_token(self):
        result = check_account_liveness(
            "existing-token",
            {"cookies": [{"name": "session", "value": "fixture"}]},
            probe_paths=("/backend-api/me",),
            refresh_access_token_fn=lambda *_args: (_ for _ in ()).throw(RuntimeError("temporary timeout")),
            session_factory=self.factory,
            session_get=lambda *_args, **_kwargs: FakeResponse(200, {"ok": True}),
        )

        self.assertEqual(result["status"], "alive")
        self.assertFalse(result["session_refreshed"])

    def test_all_401_responses_mean_saved_session_expired(self):
        result = check_account_liveness(
            "expired-token",
            probe_paths=("/one", "/two"),
            session_factory=self.factory,
            session_get=lambda *_args, **_kwargs: FakeResponse(401, {"error": {"code": "token_expired"}}),
        )

        self.assertEqual(result["status"], "session_expired")
        self.assertEqual(result["reason"], "all_probes_unauthorized")

    def test_explicit_deactivation_marker_is_deactivated(self):
        result = check_account_liveness(
            "access-token",
            probe_paths=("/backend-api/me",),
            session_factory=self.factory,
            session_get=lambda *_args, **_kwargs: FakeResponse(
                403,
                {"error": {"code": "account_deactivated"}},
            ),
        )

        self.assertEqual(result["status"], "deactivated")
        self.assertEqual(result["reason"], "account_deactivated")

    def test_temporary_http_status_is_inconclusive(self):
        for status_code in (403, 429, 500):
            with self.subTest(status_code=status_code):
                result = check_account_liveness(
                    "access-token",
                    probe_paths=("/backend-api/me",),
                    session_factory=self.factory,
                    session_get=lambda *_args, status=status_code, **_kwargs: FakeResponse(status, {"error": "temporary"}),
                )
                self.assertEqual(result["status"], "inconclusive")
                self.assertEqual(result["reason"], f"temporary_http_{status_code}")

    def test_network_error_is_inconclusive(self):
        def raise_network_error(*_args, **_kwargs):
            raise TimeoutError("fixture timeout")

        result = check_account_liveness(
            "access-token",
            probe_paths=("/backend-api/me",),
            session_factory=self.factory,
            session_get=raise_network_error,
        )

        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(result["reason"], "network_error")

    def test_missing_credentials_is_inconclusive(self):
        result = check_account_liveness("")

        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(result["reason"], "missing_credentials")

    def test_stop_event_supported_and_cancels_cleanly(self):
        import threading
        from core.task_control import TaskCancelledError

        active = threading.Event()
        result = check_account_liveness(
            "access-token",
            probe_paths=("/backend-api/me",),
            session_factory=self.factory,
            session_get=lambda *_a, **_kw: FakeResponse(200, {"id": "user-1"}),
            stop_event=active,
        )
        self.assertEqual(result["status"], "alive")

        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(TaskCancelledError):
            check_account_liveness(
                "access-token",
                probe_paths=("/backend-api/me",),
                session_factory=self.factory,
                session_get=lambda *_a, **_kw: FakeResponse(200, {"id": "user-1"}),
                stop_event=cancelled,
            )


if __name__ == "__main__":
    unittest.main()
