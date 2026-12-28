from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from core.app_models import MailAccount
from workbench.storage import AccountsRepo, SettingsRepo, TasksRepo, WorkbenchDB, ensure_migrated, migrate_legacy_state
from workbench.storage.legacy_migrator import export_legacy_snapshot


def _fake_jwt(exp: int) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"RS256"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class WorkbenchStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = WorkbenchDB(self.root / "workbench.db")
        self.accounts = AccountsRepo(self.db)
        self.tasks = TasksRepo(self.db)
        self.settings = SettingsRepo(self.db)

    def tearDown(self) -> None:
        self.db.close_all()
        self._tmp.cleanup()

    def test_account_and_session_crud_filtering_and_stats(self):
        valid_jwt = _fake_jwt(int(time.time()) + 7200)
        expired_jwt = _fake_jwt(int(time.time()) - 3600)

        self.accounts.upsert_accounts_bulk(
            [
                MailAccount("a@icloud.com", "", "", "", "raw-a", group="iCloud", status="Session已获取", openai_password="pw1", openai_mfa_enabled=True, openai_totp_secret="SEC1"),
                MailAccount("b@icloud.com", "", "", "", "raw-b", group="iCloud", status="待处理", openai_rt="rt-1"),
                MailAccount("c@outlook.com", "mpw", "cid", "rt", "raw-c", group="Outlook", status="已提链"),
            ],
            link_attempt_counts={"c@outlook.com": 3},
        )
        self.accounts.upsert_session(
            "a@icloud.com",
            {
                "access_token": valid_jwt,
                "storage_state_json": '{"cookies":[{"name":"x","value":"1"}]}',
                "liveness_status": "alive",
                "promo_status": "eligible",
                "promo_eligible": True,
                "v4_campaigns": ["plus-1-month-free"],
                "custom_legacy_field": {"nested": 42},
            },
        )
        self.accounts.upsert_session(
            "c@outlook.com",
            {
                "access_token": expired_jwt,
                "paylink_url": "https://pay.openai.com/c/pay/cs_live_test",
                "payment_link_type": "PayPal 长链接 DE/EUR",
            },
        )

        # Stats check
        stats = self.accounts.get_stats()
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["with_session"], 2)
        self.assertEqual(stats["token_valid"], 1)
        self.assertEqual(stats["with_mfa"], 1)
        self.assertEqual(stats["with_rt"], 1)
        self.assertEqual(stats["alive"], 1)
        self.assertEqual(stats["trial_eligible"], 1)
        self.assertEqual(stats["with_link"], 1)

        # Filtering checks
        res_group = self.accounts.query_accounts(group="iCloud")
        self.assertEqual(res_group["total"], 2)

        res_mfa = self.accounts.query_accounts(mfa_filter="has_mfa")
        self.assertEqual([x["email"] for x in res_mfa["items"]], ["a@icloud.com"])

        res_promo = self.accounts.query_accounts(promo_filter="eligible")
        self.assertEqual([x["email"] for x in res_promo["items"]], ["a@icloud.com"])

        res_rt = self.accounts.query_accounts(rt_filter="has_rt")
        self.assertEqual([x["email"] for x in res_rt["items"]], ["b@icloud.com"])

        res_expired = self.accounts.query_accounts(stage="token_expired")
        self.assertEqual([x["email"] for x in res_expired["items"]], ["c@outlook.com"])

        # Lossless extra_json round-trip
        sess_a = self.accounts.get_session("a@icloud.com")
        self.assertEqual(sess_a["custom_legacy_field"], {"nested": 42})
        self.assertEqual(sess_a["access_token"], valid_jwt)

        # Merge preserves extra_json when updating token
        self.accounts.upsert_session("a@icloud.com", {"access_token": valid_jwt, "liveness_status": "available"}, merge=True)
        sess_a2 = self.accounts.get_session("a@icloud.com")
        self.assertEqual(sess_a2["custom_legacy_field"], {"nested": 42})
        self.assertEqual(sess_a2["liveness_status"], "available")

        # Secret masking vs include_secrets
        detail_masked = self.accounts.get_account_detail("a@icloud.com", include_secrets=False)
        self.assertNotIn("openai_password", detail_masked)
        self.assertTrue(detail_masked["has_openai_password"])
        detail_full = self.accounts.get_account_detail("a@icloud.com", include_secrets=True)
        self.assertEqual(detail_full["openai_password"], "pw1")
        self.assertEqual(detail_full["openai_totp_secret"], "SEC1")

    def test_concurrent_multi_thread_writes_safe_under_wal(self):
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                for j in range(15):
                    em = f"u_{idx}_{j}@icloud.com"
                    self.accounts.upsert_account(MailAccount(em, "", "", "", "", group="iCloud", status="ok"))
                    self.accounts.upsert_session(em, {"access_token": f"tok-{idx}-{j}", "paylink_url": f"https://ex/{idx}/{j}"})
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(self.accounts.get_stats()["total"], 90)
        self.assertEqual(self.accounts.get_stats()["with_session"], 90)

    def test_tasks_lifecycle_and_startup_interrupted_recovery(self):
        tid = self.tasks.create_task("protocol_mfa", ["a@icloud.com", "b@icloud.com", "a@icloud.com"], config={"concurrency": 3})
        detail = self.tasks.get_task_detail(tid)
        self.assertEqual(detail["total"], 2)  # deduplicated
        self.tasks.update_task_status(tid, status="running")
        self.tasks.update_task_item(tid, "a@icloud.com", status="ok", stage="done", message="enabled", elapsed_ms=1200)
        self.tasks.update_task_status(tid, status="running")
        self.assertEqual(self.tasks.get_task_detail(tid)["succeeded"], 1)

        # Simulate crash recovery on next boot
        recovered = self.tasks.mark_interrupted_on_startup()
        self.assertEqual(recovered, 1)
        after = self.tasks.get_task_detail(tid)
        self.assertEqual(after["status"], "cancelled")
        item_b = next(i for i in after["items"] if i["email"] == "b@icloud.com")
        self.assertEqual(item_b["status"], "cancelled")

    def test_legacy_state_json_lossless_migration_and_idempotency(self):
        data_dir = self.root / "state_data"
        sess_dir = data_dir / "sessions"
        sess_dir.mkdir(parents=True)
        backup_dir = self.root / ".backups"

        email = "legacy@icloud.com"
        digest = hashlib.sha256(email.encode()).hexdigest()[:24]
        rel = f"sessions/{digest}.json"
        (data_dir / rel).write_text(
            json.dumps(
                {
                    "email": email,
                    "payload": {
                        "access_token": _fake_jwt(int(time.time()) + 3600),
                        "session_json": '{"user":{"email":"legacy@icloud.com"}}',
                        "storage_state_json": '{"cookies":[{"name":"oai-did","value":"d1"}]}',
                        "paypal_th_status": "confirmed",
                    },
                }
            ),
            encoding="utf-8",
        )
        state_file = self.root / "state.json"
        state_file.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "accounts": [
                        {
                            "email": email,
                            "password": "",
                            "client_id": "",
                            "refresh_token": "",
                            "raw": f"{email}----http://127.0.0.1:8665/api/messages",
                            "group": "iCloud",
                            "status": "MFA已开通",
                            "openai_password": "Pass123456!A",
                            "openai_mfa_enabled": True,
                            "openai_mfa_method": "authenticator",
                            "openai_totp_secret": "JBSWY3DPEHPK3PXP",
                        }
                    ],
                    "session_results": {email: {"session_file": rel}},
                    "results": {email: "https://pay.openai.com/c/pay/cs_test"},
                    "rebind_requests": {email: {"old_email": email, "new_email": "new@icloud.com", "status": "completed"}},
                    "link_attempt_counts": {email: 4},
                    "settings": {"local_proxy": "http://127.0.0.1:7890", "auth_concurrency": 5},
                }
            ),
            encoding="utf-8",
        )

        report = ensure_migrated(
            self.db,
            state_file=state_file,
            data_dir=data_dir,
            session_dir=sess_dir,
            backup_dir=backup_dir,
        )
        self.assertTrue(report.migrated)
        self.assertEqual(report.accounts_count, 1)
        self.assertEqual(report.sessions_count, 1)
        self.assertEqual(report.rebind_count, 1)
        self.assertEqual(report.settings_count, 2)
        self.assertTrue(Path(report.backup_path).exists())

        # Second call is a no-op
        report2 = ensure_migrated(self.db, state_file=state_file, data_dir=data_dir, session_dir=sess_dir, backup_dir=backup_dir)
        self.assertFalse(report2.migrated)

        # Round-trip export preserves every detail
        exported = export_legacy_snapshot(self.db)
        self.assertEqual(len(exported["accounts"]), 1)
        self.assertEqual(exported["accounts"][0]["openai_totp_secret"], "JBSWY3DPEHPK3PXP")
        self.assertEqual(exported["link_attempt_counts"][email], 4)
        self.assertEqual(exported["session_results"][email]["paypal_th_status"], "confirmed")
        self.assertEqual(exported["results"][email], "https://pay.openai.com/c/pay/cs_test")
        self.assertEqual(exported["settings"]["local_proxy"], "http://127.0.0.1:7890")

    def test_upsert_session_merge_updates_token_exp_from_refreshed_jwt(self):
        email = "refresh@icloud.com"
        old_exp = int(time.time()) - 7200
        new_exp = int(time.time()) + 86400 * 10
        old_jwt = _fake_jwt(old_exp)
        new_jwt = _fake_jwt(new_exp)

        self.accounts.upsert_account(MailAccount(email, "", "", "", "", group="iCloud", status="待处理"))
        self.accounts.upsert_session(email, {"access_token": old_jwt, "session_json": '{"v":1}'})
        self.assertEqual(self.accounts.get_session(email)["token_exp"], old_exp)
        self.assertEqual(self.accounts.get_stats()["token_valid"], 0)
        self.assertEqual(len(self.accounts.query_accounts(stage="token_expired")["items"]), 1)

        # Simulate promo_check / protocol_login merge without explicit token_exp
        merged = self.accounts.upsert_session(
            email,
            {
                "access_token": new_jwt,
                "session_json": '{"v":2}',
                "promo_status": "eligible",
                "promo_eligible": True,
            },
            merge=True,
        )
        self.assertEqual(merged["token_exp"], new_exp)
        sess = self.accounts.get_session(email)
        self.assertEqual(sess["access_token"], new_jwt)
        self.assertEqual(sess["token_exp"], new_exp)
        self.assertEqual(self.accounts.get_stats()["token_valid"], 1)
        self.assertEqual(len(self.accounts.query_accounts(stage="token_expired")["items"]), 0)
        self.assertTrue(self.accounts.get_account_detail(email)["token_valid"])

        # CamelCase accessToken in merge should also refresh access_token and token_exp
        newer_exp = new_exp + 3600
        newer_jwt = _fake_jwt(newer_exp)
        self.accounts.upsert_session(email, {"accessToken": newer_jwt}, merge=True)
        sess2 = self.accounts.get_session(email)
        self.assertEqual(sess2["access_token"], newer_jwt)
        self.assertEqual(sess2["token_exp"], newer_exp)

    def test_upsert_session_merge_non_jwt_and_reconcile_token_exps(self):
        email = "opaque@icloud.com"
        self.accounts.upsert_account(MailAccount(email, "", "", "", "", group="iCloud", status="ok"))
        self.accounts.upsert_session(email, {"access_token": "opaque-1", "token_exp": 1700000000})
        # Metadata-only merge preserves explicit token_exp for non-JWT tokens
        self.accounts.upsert_session(email, {"liveness_status": "alive"}, merge=True)
        self.assertEqual(self.accounts.get_session(email)["token_exp"], 1700000000)
        # Replacing opaque token without new token_exp does not carry over stale expiry
        self.accounts.upsert_session(email, {"access_token": "opaque-2"}, merge=True)
        self.assertEqual(self.accounts.get_session(email)["token_exp"], 0)

        # Simulate historical DB row with stale token_exp and verify reconcile_token_exps
        jwt_email = "stale@icloud.com"
        valid_exp = int(time.time()) + 7200
        self.accounts.upsert_account(MailAccount(jwt_email, "", "", "", "", group="iCloud", status="ok"))
        self.accounts.upsert_session(jwt_email, {"access_token": _fake_jwt(valid_exp)})
        with self.db.write_tx() as conn:
            conn.execute("UPDATE account_sessions SET token_exp = ? WHERE email = ?", (1700000000, jwt_email))
        self.assertFalse(self.accounts.get_account_detail(jwt_email)["token_valid"])
        self.assertEqual(self.accounts.reconcile_token_exps(), 1)
        self.assertEqual(self.accounts.reconcile_token_exps(), 0)
        self.assertEqual(self.accounts.get_session(jwt_email)["token_exp"], valid_exp)
        self.assertTrue(self.accounts.get_account_detail(jwt_email)["token_valid"])

    def test_plan_expiry_extract_reconcile_filter_and_sort(self):
        from datetime import datetime, timedelta, timezone

        now_dt = datetime.now(timezone.utc)
        soon_iso = (now_dt + timedelta(days=2, hours=5)).isoformat(timespec="seconds")
        later_iso = (now_dt + timedelta(days=25)).isoformat(timespec="seconds")
        past_iso = (now_dt - timedelta(days=3)).isoformat(timespec="seconds")

        self.accounts.upsert_account(MailAccount("soon@icloud.com", "", "", "", "", account_type="team", group="iCloud"))
        self.accounts.upsert_account(MailAccount("later@icloud.com", "", "", "", "", account_type="plus", group="iCloud"))
        self.accounts.upsert_account(MailAccount("expired@icloud.com", "", "", "", "", account_type="plus", group="iCloud"))
        self.accounts.upsert_account(MailAccount("free@icloud.com", "", "", "", "", account_type="free", group="iCloud"))

        self.accounts.upsert_session(
            "soon@icloud.com",
            {
                "access_token": "tok-1",
                "v4_workspaces": [
                    {"account_id": "ws-free", "plan_type": "free", "active": True, "expires_at": ""},
                    {"account_id": "ws-team", "plan_type": "team", "structure": "workspace", "name": "MyTeam", "active": True, "expires_at": soon_iso},
                ],
                "team_workspaces": [
                    {"account_id": "ws-team", "plan_type": "team", "structure": "workspace", "name": "MyTeam", "active": True, "expires_at": soon_iso},
                ],
            },
        )
        self.accounts.upsert_session(
            "later@icloud.com",
            {
                "access_token": "tok-2",
                "v4_workspaces": [
                    {"account_id": "ws-plus", "plan_type": "plus", "active": True, "expires_at": later_iso},
                ],
            },
        )
        self.accounts.upsert_session(
            "expired@icloud.com",
            {
                "access_token": "tok-3",
                "v4_workspaces": [
                    {"account_id": "ws-old", "plan_type": "plus", "active": True, "expires_at": past_iso},
                ],
            },
        )

        # Simulate historical DB row without plan_exp and verify reconcile_plan_exps backfills it
        with self.db.write_tx() as conn:
            conn.execute("UPDATE account_sessions SET plan_exp = 0, plan_expires_at = '' WHERE email = ?", ("later@icloud.com",))
        self.assertEqual(self.accounts.reconcile_plan_exps(), 1)
        self.assertEqual(self.accounts.reconcile_plan_exps(), 0)

        detail_soon = self.accounts.get_account_detail("soon@icloud.com")
        self.assertGreater(detail_soon["plan_exp"], int(time.time()))
        self.assertEqual(detail_soon["plan_expires_at"], soon_iso)
        self.assertEqual(detail_soon["plan_days_left"], 2)

        stats = self.accounts.get_stats()
        self.assertEqual(stats["expiring_soon"], 1)
        self.assertEqual(stats["plan_expired"], 1)

        q_soon = self.accounts.query_accounts(stage="expiring_soon")
        self.assertEqual([x["email"] for x in q_soon["items"]], ["soon@icloud.com"])

        q_3d = self.accounts.query_accounts(stage="expiring_3d")
        self.assertEqual([x["email"] for x in q_3d["items"]], ["soon@icloud.com"])

        q_exp = self.accounts.query_accounts(stage="plan_expired")
        self.assertEqual([x["email"] for x in q_exp["items"]], ["expired@icloud.com"])

        # Ascending plan_exp sort puts accounts with plan_exp first (earliest -> latest), and 0/free last
        q_asc = self.accounts.query_accounts(sort_by="plan_exp", sort_dir="asc")
        self.assertEqual(
            [x["email"] for x in q_asc["items"]],
            ["expired@icloud.com", "soon@icloud.com", "later@icloud.com", "free@icloud.com"],
        )

    def test_upsert_session_clear_fields_and_atomic_merge_concurrency(self):
        email = "atomic@icloud.com"
        self.accounts.upsert_account(MailAccount(email, "", "", "", "", group="iCloud", status="ok"))
        self.accounts.upsert_session(
            email,
            {
                "access_token": _fake_jwt(int(time.time()) + 3600),
                "session_json": '{"accessToken":"tok","user":{"email":"atomic@icloud.com"}}',
                "storage_state_json": '{"cookies":[{"name":"oai-did","value":"d1"}]}',
                "paylink_url": "https://pay.openai.com/c/pay/keep_me",
                "promo_eligible": True,
            },
        )

        # Concurrent merge writers updating disjoint keys must never clobber each other
        errors: list[Exception] = []

        def writer(idx: int) -> None:
            try:
                self.accounts.upsert_session(email, {f"concurrent_k_{idx}": f"val-{idx}"}, merge=True)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        merged = self.accounts.get_session(email)
        for i in range(12):
            self.assertEqual(merged[f"concurrent_k_{i}"], f"val-{i}")

        # clear_fields explicitly wipes auth/session tokens while preserving paylink & promo metadata
        self.accounts.upsert_session(
            email,
            {},
            merge=True,
            clear_fields=("access_token", "token_exp", "session_json", "storage_state_json"),
        )
        after = self.accounts.get_session(email)
        self.assertEqual(after["access_token"], "")
        self.assertEqual(after["token_exp"], 0)
        self.assertEqual(after["session_json"], "")
        self.assertEqual(after["storage_state_json"], "")
        self.assertEqual(after["paylink_url"], "https://pay.openai.com/c/pay/keep_me")
        self.assertTrue(after["promo_eligible"])
        self.assertEqual(self.accounts.get_stats()["with_session"], 0)

    def test_session_compaction_and_idempotent_compact_existing_sessions(self):
        email = "bloat@icloud.com"
        self.accounts.upsert_account(MailAccount(email, "", "", "", "", group="iCloud", status="ok"))

        huge_statsig_blob = "X" * 80000
        bloated_storage = json.dumps(
            {
                "cookies": [{"name": "__Secure-next-auth.session-token", "value": "keep-cookie", "domain": ".chatgpt.com"}],
                "origins": [
                    {
                        "origin": "https://chatgpt.com",
                        "localStorage": [
                            {"name": "statsig.cached.evaluations.12345", "value": huge_statsig_blob},
                            {"name": "statsig.session_id.abc", "value": "drop-me"},
                            {"name": "oai/apps/keep_setting", "value": "keep-value"},
                        ],
                    }
                ],
            }
        )
        bloated_session = json.dumps(
            {
                "user": {"id": "user-1", "email": email, "WARNING_BANNER": "Y" * 10000},
                "account": {"id": "acct-1", "planType": "plus"},
                "accessToken": "at-keep-123",
                "expires": "2099-01-01T00:00:00.000Z",
                "authProvider": "openai",
                "marketingEligibility": {"campaigns": ["Z" * 20000]},
                "rumViewTags": {"tags": ["R" * 10000]},
                "WARNING_BANNER": {"html": "B" * 10000},
            },
            indent=2,
        )

        # 1) Compaction runs automatically on write
        self.accounts.upsert_session(
            email,
            {
                "access_token": "at-keep-123",
                "session_json": bloated_session,
                "storage_state_json": bloated_storage,
            },
        )
        saved = self.accounts.get_session(email)
        self.assertLess(len(saved["storage_state_json"]), 1000)
        self.assertLess(len(saved["session_json"]), 1000)
        self.assertNotIn("statsig.cached.evaluations", saved["storage_state_json"])
        self.assertIn("keep-cookie", saved["storage_state_json"])
        self.assertIn("oai/apps/keep_setting", saved["storage_state_json"])

        sj = json.loads(saved["session_json"])
        self.assertEqual(sj["accessToken"], "at-keep-123")
        self.assertEqual(sj["expires"], "2099-01-01T00:00:00.000Z")
        self.assertEqual(sj["authProvider"], "openai")
        self.assertEqual(sj["user"]["email"], email)
        self.assertEqual(sj["account"]["planType"], "plus")
        self.assertNotIn("marketingEligibility", sj)
        self.assertNotIn("rumViewTags", sj)
        self.assertNotIn("WARNING_BANNER", sj)
        self.assertNotIn("WARNING_BANNER", sj["user"])

        # 2) Simulate legacy bloated row in DB and run compact_existing_sessions()
        with self.db.write_tx() as conn:
            conn.execute(
                "UPDATE account_sessions SET session_json = ?, storage_state_json = ? WHERE email = ?",
                (bloated_session, bloated_storage, email),
            )
        r1 = self.accounts.compact_existing_sessions()
        self.assertEqual(r1["compacted"], 1)
        self.assertGreater(r1["bytes_saved"], 100000)
        # Idempotent second pass
        r2 = self.accounts.compact_existing_sessions()
        self.assertEqual(r2["compacted"], 0)
        self.assertEqual(r2["bytes_saved"], 0)

    def test_batch_queries_chunked_bulk_ops_and_versioned_cache_invalidation(self):
        # Create >500 accounts to verify 500-item chunking on bulk updates and deletes
        emails = [f"bulk_{i:04d}@icloud.com" for i in range(620)]
        self.accounts.upsert_accounts_bulk(
            [MailAccount(em, "", "", "", em, group="Init", status="pending") for em in emails]
        )
        all_set = self.accounts.list_all_emails_set()
        self.assertEqual(len(all_set), 620)
        self.assertIn("bulk_0000@icloud.com", all_set)

        # Stats & groups cache hit then auto-invalidated on write
        stats1 = self.accounts.get_stats()
        groups1 = self.accounts.list_groups()
        self.assertEqual(stats1["total"], 620)
        self.assertEqual(groups1, [{"name": "Init", "count": 620}])

        updated_grp = self.accounts.set_group_bulk(emails, "Moved")
        self.assertEqual(updated_grp, 620)
        groups2 = self.accounts.list_groups()
        self.assertEqual(groups2, [{"name": "Moved", "count": 620}])

        updated_notes = self.accounts.set_notes_bulk(emails, "tag1", append=True)
        self.assertEqual(updated_notes, 620)

        # Batch fetch accounts & sessions (case-insensitive lookup + dict & attribute access)
        self.accounts.upsert_session("bulk_0005@icloud.com", {"access_token": "tok-5", "promo_eligible": False})
        accts_map = self.accounts.get_accounts_by_emails(["BULK_0005@ICLOUD.COM", "bulk_0619@icloud.com"])
        self.assertEqual(len(accts_map), 2)
        self.assertEqual(accts_map["BULK_0005@ICLOUD.COM"]["notes"], "tag1")
        self.assertEqual(accts_map["bulk_0005@icloud.com"].email, "bulk_0005@icloud.com")
        sess_map = self.accounts.get_sessions_by_emails(["BULK_0005@ICLOUD.COM", "missing@icloud.com"])
        self.assertEqual(len(sess_map), 1)
        self.assertEqual(sess_map["bulk_0005@icloud.com"]["access_token"], "tok-5")

        # Materialized promo_eligible=-1 filters not_eligible without LIKE scan
        q_not_elig = self.accounts.query_accounts(promo_filter="not_eligible")
        self.assertEqual([x["email"] for x in q_not_elig["items"]], ["bulk_0005@icloud.com"])

        deleted = self.accounts.delete_accounts(emails)
        self.assertEqual(deleted, 620)
        self.assertEqual(self.accounts.get_stats()["total"], 0)


if __name__ == "__main__":
    unittest.main()
