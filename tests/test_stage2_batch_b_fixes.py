"""Regression tests for Stage 2 (Batch B) fixes."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from adapters.account_io import parse_account_line
from core.app_models import MailAccount
from core.app_state import StateStore
from engines.protocol_login_core.cookie_refresh import _lock_single_login_proxy
from engines.protocol_login_core.fingerprint_store import audit_fingerprint
from engines.protocol_login_core.register_profile import firefox_windows_profile
from workbench.api.context import WorkbenchRuntime
from workbench.infra.exporters import build_export_bundle
from workbench.storage.legacy_migrator import export_legacy_snapshot


class Stage2BatchBFixesTests(unittest.TestCase):
    def test_legacy_snapshot_export_and_state_store_load_preserve_sessions(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            rt = WorkbenchRuntime(db_path=td_path / "wb.db", auto_migrate_legacy=False)
            try:
                acct = MailAccount(
                    email="keep@example.test",
                    password="pw",
                    client_id="cid",
                    refresh_token="rt",
                    raw="keep@example.test----pw----cid----rt",
                )
                rt.accounts.upsert_account(acct)
                rt.accounts.upsert_session(
                    acct.email,
                    {"access_token": "at_secret_123", "paylink_url": "https://pay.openai.com/c/pay/cs_1"},
                )
                snap = export_legacy_snapshot(rt.db)
                self.assertEqual(snap["schema_version"], 1)
            finally:
                rt.close()

            # Load as schema_version=1 snapshot
            sf1 = td_path / "state_v1.json"
            sf1.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            store1 = StateStore(sf1, data_dir=td_path / "d1", session_dir=td_path / "d1/s", schema_version=2)
            loaded1 = store1.load()
            self.assertEqual(loaded1["session_results"]["keep@example.test"]["access_token"], "at_secret_123")

            # Also verify historical schema_version=2 inline snapshot recovers sessions without loss
            snap_v2 = {**snap, "schema_version": 2}
            sf2 = td_path / "state_v2.json"
            sf2.write_text(json.dumps(snap_v2, ensure_ascii=False), encoding="utf-8")
            store2 = StateStore(sf2, data_dir=td_path / "d2", session_dir=td_path / "d2/s", schema_version=2)
            loaded2 = store2.load()
            self.assertEqual(loaded2["session_results"]["keep@example.test"]["access_token"], "at_secret_123")

    def test_account_io_roundtrip_icloud_4part_without_totp(self):
        with tempfile.TemporaryDirectory() as td:
            rt = WorkbenchRuntime(db_path=Path(td) / "wb.db", auto_migrate_legacy=False)
            try:
                a2 = MailAccount(
                    email="no2fa@icloud.com",
                    password="",
                    client_id="",
                    refresh_token="",
                    raw="",
                    openai_password="GptPass!456",
                    openai_totp_secret="",
                    mail_api_url="https://mail.example.test/messages/no2fa",
                )
                rt.accounts.upsert_account(a2)

                exported_ic = build_export_bundle(rt.db, "icloud_4part", emails=["no2fa@icloud.com"])["content"].strip()
                parsed_ic = parse_account_line(exported_ic)
                self.assertEqual(parsed_ic.email, "no2fa@icloud.com")
                self.assertEqual(parsed_ic.openai_password, "GptPass!456")
                self.assertEqual(parsed_ic.openai_totp_secret, "")
                self.assertEqual(parsed_ic.mail_api_url, "https://mail.example.test/messages/no2fa")
            finally:
                rt.close()

    def test_cookie_refresh_sticky_proxy_and_firefox_fingerprint_audit(self):
        p1 = _lock_single_login_proxy("http://user-session-{session}:pass@proxy.example:8000", "alice@example.com")
        p2 = _lock_single_login_proxy("http://user-session-{session}:pass@proxy.example:8000", "alice@example.com")
        p3 = _lock_single_login_proxy("http://user-session-{session}:pass@proxy.example:8000", "bob@example.com")
        self.assertNotIn("{session}", p1)
        self.assertEqual(p1, p2)
        self.assertNotEqual(p1, p3)

        p4 = _lock_single_login_proxy("http://user-session-old123:pass@proxy.example:8000", "alice@example.com")
        self.assertNotIn("old123", p4)

        ff = firefox_windows_profile(region="US")
        audit = audit_fingerprint(ff, "11111111-2222-4333-8444-555555555555")
        self.assertTrue(audit["ok"], f"Firefox fingerprint audit unexpectedly failed: {audit['errors']}")


if __name__ == "__main__":
    unittest.main()
