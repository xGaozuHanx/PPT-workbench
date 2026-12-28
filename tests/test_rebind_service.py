import json
import threading
import unittest

from adapters.rebind_service import (
    BEGIN_PATH,
    ELIGIBILITY_PATH,
    VERIFY_PATH,
    RebindFlowError,
    RebindProtocolClient,
    execute_rebind_flow,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text or json.dumps(self._payload)

    def json(self):
        return self._payload


class FakeHttpSession:
    def __init__(self):
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return FakeResponse(payload={"eligible": True, "eligibility_type": "password"})

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return FakeResponse(payload={"ok": True})


class FakeMailReader:
    def __init__(self, *, stop_event=None):
        self.stop_event = stop_event
        self.excluded = set()

    def snapshot_code_message_ids(self, *, limit=100):
        self.snapshot_limit = limit
        return {"old-message"}

    def wait_for_code(self, **kwargs):
        self.excluded = set(kwargs.get("exclude_message_ids") or set())
        if self.stop_event is not None:
            self.stop_event.set()
        return {"message_id": "new-message", "code": "246810"}


class FakeAutoCreatingMailReader(FakeMailReader):
    def __init__(self):
        super().__init__()
        self.mailbox_address = ""

    def snapshot_code_message_ids(self, *, limit=100):
        self.mailbox_address = "auto-created@example.test"
        return super().snapshot_code_message_ids(limit=limit)


class FakeRestrictedMailReader(FakeMailReader):
    mailbox_address = ""

    def snapshot_code_message_ids(self, *, limit=100):
        raise RuntimeError("Smailr 域名或套餐限制: 该域名要求用户等级 4 及以上，您当前等级为 0")


class FakeFlowClient:
    def __init__(self, *, reauth=False, refreshed=False):
        self.reauth = reauth
        self.refreshed = refreshed
        self.verify_calls = []
        self.begin_calls = []

    def eligibility(self):
        if self.reauth and not self.refreshed:
            raise RebindFlowError("REAUTH_REQUIRED", "fixture")
        return {"eligible": True, "eligibility_type": "password"}

    def begin(self, new_email):
        self.begin_calls.append(new_email)
        return {"ok": True}

    def verify(self, new_email, code):
        self.verify_calls.append((new_email, code))
        return {"ok": True}

    def rebuilt(self, access_token, storage_state_json):
        self.rebuilt_args = (access_token, storage_state_json)
        self.rebuilt_client = FakeFlowClient(refreshed=True)
        return self.rebuilt_client

    def refresh_cookie_session(self, expected_email):
        return {
            "session_json": json.dumps({"user": {"email": expected_email}}),
            "access_token": "NEW_AT",
        }


class FakeFlowClientWithoutSessionRefresh(FakeFlowClient):
    def refresh_cookie_session(self, expected_email):
        return {"session_json": "", "access_token": "", "email": ""}


class RebindProtocolTests(unittest.TestCase):
    def test_protocol_uses_real_change_email_endpoints_and_payloads(self):
        session = FakeHttpSession()
        client = RebindProtocolClient("fixture-token", {}, session=session)

        client.eligibility()
        client.begin("new@example.test")
        client.verify("new@example.test", "246810")

        self.assertTrue(session.calls[0][1].endswith(ELIGIBILITY_PATH))
        self.assertTrue(session.calls[1][1].endswith(BEGIN_PATH))
        self.assertEqual(session.calls[1][2]["json"], {"email": "new@example.test"})
        self.assertTrue(session.calls[2][1].endswith(VERIFY_PATH))
        self.assertEqual(
            session.calls[2][2]["json"],
            {"email": "new@example.test", "code": "246810"},
        )

    def test_flow_ignores_preexisting_mail_and_confirms_new_session_email(self):
        client = FakeFlowClient()
        mail = FakeMailReader()

        result = execute_rebind_flow(
            client,
            old_email="old@example.test",
            new_email="new@example.test",
            mail_reader=mail,
        )

        self.assertEqual(mail.excluded, {"old-message"})
        self.assertEqual(client.verify_calls, [("new@example.test", "246810")])
        self.assertTrue(result.official_verified)
        self.assertEqual(result.confirmation, "cookie_session")
        self.assertEqual(result.session_email, "new@example.test")

    def test_reauth_refreshes_session_then_restarts_flow(self):
        client = FakeFlowClient(reauth=True)

        result = execute_rebind_flow(
            client,
            old_email="old@example.test",
            new_email="new@example.test",
            mail_reader=FakeMailReader(),
            session_refresher=lambda: {
                "access_token": "FRESH_AT",
                "storage_state_json": '{"cookies":[]}',
            },
        )

        self.assertEqual(client.rebuilt_args, ("FRESH_AT", '{"cookies":[]}'))
        self.assertEqual(client.rebuilt_client.begin_calls, ["new@example.test"])
        self.assertTrue(result.official_verified)

    def test_auto_created_mailbox_becomes_begin_and_verify_target(self):
        client = FakeFlowClient()
        mail = FakeAutoCreatingMailReader()
        targets = []

        result = execute_rebind_flow(
            client,
            old_email="old@example.test",
            new_email="",
            mail_reader=mail,
            target_email_callback=targets.append,
        )

        self.assertEqual(targets, ["auto-created@example.test"])
        self.assertEqual(client.begin_calls, ["auto-created@example.test"])
        self.assertEqual(client.verify_calls, [("auto-created@example.test", "246810")])
        self.assertEqual(result.new_email, "auto-created@example.test")
        self.assertEqual(result.session_email, "auto-created@example.test")

    def test_domain_plan_restriction_has_actionable_error_code(self):
        with self.assertRaises(RebindFlowError) as raised:
            execute_rebind_flow(
                FakeFlowClient(),
                old_email="old@example.test",
                new_email="",
                mail_reader=FakeRestrictedMailReader(),
            )

        self.assertEqual(raised.exception.code, "SMAILR_PLAN_RESTRICTED")
        self.assertIn("关闭“自动创建”", raised.exception.message)

    def test_manual_code_provider_skips_mail_reader_and_verifies_entered_code(self):
        client = FakeFlowClient()
        requested_emails = []

        result = execute_rebind_flow(
            client,
            old_email="old@example.test",
            new_email="new@example.test",
            mail_reader=None,
            manual_code_provider=lambda email_addr: requested_emails.append(email_addr) or "975310",
        )

        self.assertEqual(requested_emails, ["new@example.test"])
        self.assertEqual(client.begin_calls, ["new@example.test"])
        self.assertEqual(client.verify_calls, [("new@example.test", "975310")])
        self.assertEqual(result.new_email, "new@example.test")

    def test_verified_rebind_does_not_require_new_email_login(self):
        client = FakeFlowClientWithoutSessionRefresh()

        result = execute_rebind_flow(
            client,
            old_email="old@example.test",
            new_email="new@example.test",
            manual_code_provider=lambda _email_addr: "975310",
        )

        self.assertTrue(result.official_verified)
        self.assertEqual(result.confirmation, "verify_response")
        self.assertEqual(result.session_email, "")

    def test_manual_code_provider_rejects_non_six_digit_value(self):
        with self.assertRaises(RebindFlowError) as raised:
            execute_rebind_flow(
                FakeFlowClient(),
                old_email="old@example.test",
                new_email="new@example.test",
                manual_code_provider=lambda _email_addr: "123",
            )

        self.assertEqual(raised.exception.code, "MANUAL_CODE_INVALID")

    def test_manual_code_provider_stop_is_cancelled(self):
        stop_event = threading.Event()
        stop_event.set()

        with self.assertRaises(RebindFlowError) as raised:
            execute_rebind_flow(
                FakeFlowClient(),
                old_email="old@example.test",
                new_email="new@example.test",
                manual_code_provider=lambda _email_addr: "",
                stop_event=stop_event,
            )

        self.assertEqual(raised.exception.code, "CANCELLED")

    def test_stop_after_mail_prevents_verify(self):
        stop_event = threading.Event()
        client = FakeFlowClient()

        with self.assertRaises(RebindFlowError) as raised:
            execute_rebind_flow(
                client,
                old_email="old@example.test",
                new_email="new@example.test",
                mail_reader=FakeMailReader(stop_event=stop_event),
                stop_event=stop_event,
            )

        self.assertEqual(raised.exception.code, "CANCELLED")
        self.assertEqual(client.verify_calls, [])


if __name__ == "__main__":
    unittest.main()
