import base64
import json
import unittest
from unittest.mock import patch

from adapters import account_io
from adapters.app_common import ACCOUNT_DEFAULT_GROUP, ACCOUNT_ICLOUD_GROUP, ACCOUNT_OUTLOOK_GROUP
from core.app_models import MailAccount


def _b64url(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")


def _jwt(payload: dict) -> str:
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}))
    body = _b64url(json.dumps(payload, separators=(",", ":")))
    return f"{header}.{body}.signature-dummy"


class AccountIoRoundTripTests(unittest.TestCase):
    def test_four_segment_parse(self):
        acct = account_io.parse_account_line("user@outlook.com----pw----cid----rt")
        self.assertEqual(acct.email, "user@outlook.com")
        self.assertEqual(acct.client_id, "cid")
        self.assertEqual(acct.refresh_token, "rt")

    def test_icloud_mail_url_format_parse_and_roundtrip(self):
        line = "user@icloud.com----https://mail.example/messages/TOKEN/user%40icloud.com"

        acct = account_io.parse_account_line(line)

        self.assertEqual(acct.email, "user@icloud.com")
        self.assertEqual(acct.mail_api_url, "https://mail.example/messages/TOKEN/user%40icloud.com")
        self.assertEqual(acct.auth_phone_sms_url, "")
        self.assertEqual(acct.raw, line)
        self.assertEqual(acct.group, ACCOUNT_ICLOUD_GROUP)
        back = account_io.account_from_dict(account_io.account_to_dict(acct))
        self.assertEqual(back.mail_api_url, acct.mail_api_url)
        self.assertEqual(account_io.account_export_line(back), line)

    def test_icloud_mail_url_drops_trailing_status_badge(self):
        line = "user@icloud.com----https://mail.example/s/TOKEN/user@icloud.com（未接）"

        acct = account_io.parse_account_line(line)

        expected = "https://mail.example/s/TOKEN/user@icloud.com"
        self.assertEqual(acct.mail_api_url, expected)
        self.assertEqual(acct.raw, f"user@icloud.com----{expected}")

    def test_encoded_icloud_mail_url_drops_trailing_status_badge(self):
        acct = account_io.account_from_dict({
            "email": "user@icloud.com",
            "mail_api_url": "https://mail.example/s/TOKEN/user%40icloud.com%EF%BC%88%E6%9C%AA%E6%8E%A5%EF%BC%89",
        })

        self.assertEqual(acct.mail_api_url, "https://mail.example/s/TOKEN/user%40icloud.com")

    def test_legacy_icloud_url_migrates_from_sms_field(self):
        back = account_io.account_from_dict({
            "email": "user@icloud.com",
            "auth_phone_sms_url": "https://mail.example/messages/TOKEN/user%40icloud.com",
        })

        self.assertEqual(back.mail_api_url, "https://mail.example/messages/TOKEN/user%40icloud.com")
        self.assertEqual(back.auth_phone_sms_url, "")

    def test_legacy_icloud_short_route_migrates_from_sms_field(self):
        back = account_io.account_from_dict({
            "email": "user@icloud.com",
            "auth_phone_sms_url": "https://icloud-api.top/s/TOKEN/user@icloud.com（未接）",
        })

        self.assertEqual(back.mail_api_url, "https://icloud-api.top/s/TOKEN/user@icloud.com")
        self.assertEqual(back.auth_phone_sms_url, "")

    def test_mailbox_provider_groups(self):
        outlook = account_io.parse_account_line("user@hotmail.com----pw----cid----rt")
        icloud = account_io.parse_account_line("user@icloud.com")
        generic = account_io.parse_account_line("user@example.com")

        self.assertEqual(outlook.group, ACCOUNT_OUTLOOK_GROUP)
        self.assertEqual(icloud.group, ACCOUNT_ICLOUD_GROUP)
        self.assertEqual(generic.group, ACCOUNT_DEFAULT_GROUP)

    def test_legacy_ungrouped_provider_account_is_migrated(self):
        outlook = account_io.account_from_dict({
            "email": "user@outlook.com",
            "password": "pw",
            "client_id": "cid",
            "refresh_token": "rt",
            "raw": "user@outlook.com----pw----cid----rt",
            "group": ACCOUNT_DEFAULT_GROUP,
        })

        self.assertEqual(outlook.group, ACCOUNT_OUTLOOK_GROUP)

    def test_to_from_dict_roundtrip(self):
        acct = account_io.parse_account_line("user@outlook.com----pw----cid----rt")
        acct.account_type = "plus"
        acct.status = "长链已提取"
        acct.group = "VIP"
        acct.created_at = "2026-08-01T10:20:30+08:00"
        acct.updated_at = "2026-08-09T11:22:33+08:00"
        acct.last_activity = "长链已提取"
        back = account_io.account_from_dict(account_io.account_to_dict(acct))
        self.assertEqual(back.email, "user@outlook.com")
        self.assertEqual(back.client_id, "cid")
        self.assertEqual(back.refresh_token, "rt")
        self.assertEqual(back.account_type, "plus")
        self.assertEqual(back.group, "VIP")
        self.assertEqual(back.created_at, "2026-08-01T10:20:30+08:00")
        self.assertEqual(back.updated_at, "2026-08-09T11:22:33+08:00")
        self.assertEqual(back.last_activity, "长链已提取")

    def test_legacy_account_keeps_unknown_time_instead_of_looking_new(self):
        back = account_io.account_from_dict({"email": "legacy@example.com"})

        self.assertEqual(back.created_at, "")
        self.assertEqual(back.updated_at, "")
        self.assertEqual(back.last_activity, "历史账号")

    def test_imported_session_persisted_and_restored(self):
        acct = MailAccount(email="s@outlook.com", password="p", client_id="c", refresh_token="r",
                           raw="s@outlook.com----p----c----r",
                           imported_session={"access_token": "AT", "storage_state_json": "X"})
        data = account_io.account_to_dict(acct)
        self.assertIn("imported_session", data)
        back = account_io.account_from_dict(data)
        self.assertEqual(back.imported_session.get("access_token"), "AT")

    def test_lean_reload_without_session_blob(self):
        # 复现 state.json 精简后：raw 为精简凭据行、无 imported_session，仍能重建账号身份
        data = {"email": "s@outlook.com", "password": "p", "client_id": "c", "refresh_token": "r",
                "raw": "s@outlook.com----p----c----r", "account_type": "plus", "status": "", "group": "默认分组"}
        back = account_io.account_from_dict(data)
        self.assertEqual(back.email, "s@outlook.com")
        self.assertEqual(back.client_id, "c")
        self.assertEqual(back.account_type, "plus")
        self.assertFalse(back.imported_session)


class DetectAccountTypeFromAtTests(unittest.TestCase):
    def _auth_token(self, plan_type: str = "free") -> str:
        return _jwt({"https://api.openai.com/auth": {"chatgpt_account_id": "id-1", "chatgpt_plan_type": plan_type}})

    def test_free(self):
        self.assertEqual(account_io.detect_account_type_from_access_token(self._auth_token("free")), ("free", "chatgpt_plan_type=free"))

    def test_plus(self):
        self.assertEqual(account_io.detect_account_type_from_access_token(self._auth_token("plus")), ("plus", "chatgpt_plan_type=plus"))

    def test_team(self):
        self.assertEqual(account_io.detect_account_type_from_access_token(self._auth_token("team")), ("team", "chatgpt_plan_type=team"))

    def test_pro_maps_to_plus(self):
        account_type, detail = account_io.detect_account_type_from_access_token(self._auth_token("chatgptpro"))
        self.assertEqual(account_type, "plus")

    def test_unknown_plan_reports_unknown(self):
        account_type, _detail = account_io.detect_account_type_from_access_token(self._auth_token("custom_xyz"))
        self.assertEqual(account_type, "")

    def test_payload_type_detection_accepts_camel_case_and_paid_wins_over_stale_free_flag(self):
        account_type, detail = account_io.infer_account_type_from_payload({
            "profile": {"isPlusUser": False},
            "subscription": {"planType": "chatgptplusplan"},
        })
        self.assertEqual(account_type, "plus")
        self.assertIn("planType=chatgptplusplan", detail)

    def test_access_token_type_detection_falls_back_to_account_endpoint(self):
        token = _jwt({"sub": "user-1"})

        class Session:
            def close(self):
                pass

        class Response:
            ok = True
            status_code = 200

            def json(self):
                return {"planType": "team"}

        with (
            patch("adapters.account_io._build_chatgpt_probe_session", return_value=Session()),
            patch("adapters.account_io._probe_session_get_with_transport_fallback", return_value=Response()),
        ):
            account_type, detail = account_io.detect_openai_account_type_from_access_token(token)

        self.assertEqual(account_type, "team")
        self.assertIn("planType=team", detail)

    def test_enterprise_maps_to_team(self):
        account_type, _detail = account_io.detect_account_type_from_access_token(self._auth_token("enterprise"))
        self.assertEqual(account_type, "team")

    def test_business_maps_to_team(self):
        account_type, _detail = account_io.detect_account_type_from_access_token(self._auth_token("business"))
        self.assertEqual(account_type, "team")

    def test_old_format_profile_flag(self):
        token = _jwt({"https://api.openai.com/profile": {"gpt_plus_subscriber": True, "email": "a@b.com"}})
        self.assertEqual(account_io.detect_account_type_from_access_token(token)[0], "plus")

    def test_no_plan_field_returns_empty(self):
        self.assertEqual(account_io.detect_account_type_from_access_token(_jwt({"sub": "x"})), ("", "AT 声明中未找到 chatgpt_plan_type"))

    def test_invalid_token_returns_empty(self):
        self.assertEqual(account_io.detect_account_type_from_access_token("not-a-jwt"), ("", "AT 声明中未找到 chatgpt_plan_type"))

    def test_parse_account_info(self):
        token = _jwt({
            "sub": "user-1",
            "iat": 1_700_000_000,
            "exp": 1_700_003_600,
            "https://api.openai.com/auth": {
                "chatgpt_account_id": "account-1",
                "chatgpt_user_id": "user-1",
                "chatgpt_plan_type": "plus",
                "organizations": [{"id": "org-1"}],
            },
            "https://api.openai.com/profile": {"email": "parsed@example.com"},
        })

        info = account_io.parse_access_token_account_info(token)

        self.assertEqual(info["email"], "parsed@example.com")
        self.assertEqual(info["account_id"], "account-1")
        self.assertEqual(info["user_id"], "user-1")
        self.assertEqual(info["organization_id"], "org-1")
        self.assertEqual(info["account_type"], "plus")
        self.assertEqual(info["expires_at"], "2023-11-14T23:13:20Z")

    def test_raw_at_import_gets_email_and_type_automatically(self):
        token = _jwt({
            "https://api.openai.com/auth": {"chatgpt_account_id": "account-1", "chatgpt_plan_type": "team"},
            "https://api.openai.com/profile": {"email": "team@example.com"},
        })

        record = account_io.normalize_session_import_record(token)

        self.assertEqual(record["email"], "team@example.com")
        self.assertEqual(record["account_type"], "team")
        self.assertEqual(record["account_info"]["account_id"], "account-1")

    def test_apply_account_info_updates_account_type_and_session(self):
        token = self._auth_token("plus")
        account = MailAccount("a@example.com", "", "", "", "", account_type="free")
        payload = {"access_token": token}

        info, changed = account_io.apply_access_token_account_info(account, payload)

        self.assertTrue(changed)
        self.assertEqual(account.account_type, "plus")
        self.assertEqual(payload["account_info"], info)

    def test_session_json_account_uses_email_from_at(self):
        token = _jwt({
            "https://api.openai.com/auth": {"chatgpt_plan_type": "plus"},
            "https://api.openai.com/profile": {"email": "json@example.com"},
        })

        account = account_io.parse_account_line(json.dumps({"access_token": token}))

        self.assertEqual(account.email, "json@example.com")
        self.assertEqual(account.account_type, "plus")


if __name__ == "__main__":
    unittest.main()
