"""Comprehensive Batch 2A tests: HeroSMS, SQLite concurrency/reaping/maintenance, async logs, importer/exporter & account_io."""
from __future__ import annotations

import base64
import gc
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from adapters import account_io
from core.app_models import MailAccount
from adapters.hero_sms import (
    Activation,
    HeroSmsClient,
    HeroSmsConfig,
    HeroSmsPhoneProvider,
    _DELAYED_CANCEL_QUEUE,
    get_hero_sms_client,
    reset_hero_sms_caches,
)
from engines.register_worker_pkg.phone_verify import PhoneVerifyMixin
from workbench.infra.account_importer import (
    import_accounts_from_text,
    import_sessions_from_text,
    split_emails_preview,
)
from workbench.infra.exporters import build_export_bundle
from workbench.protocol.security import _resolve_fp, verify_phone_via_protocol
from workbench.storage import AccountsRepo, LogsRepo, SQLiteBackupManager, TasksRepo, WorkbenchDB


def _b64url(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _make_jwt(payload: dict) -> str:
    return f"{_b64url({'alg': 'RS256'})}.{_b64url(payload)}.sig"


class TestWorkbenchDBConcurrencyAndReaping(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = WorkbenchDB(self.root / "db_conc.db")
        self.accounts = AccountsRepo(self.db)

    def tearDown(self) -> None:
        self.db.close_all()
        self._tmp.cleanup()

    def test_close_current_thread_and_orphan_connection_reaping(self) -> None:
        # 1) Explicit close_current_thread removes connection immediately
        conn1 = self.db.connect()
        self.assertIn(conn1, self.db._all_conns)
        self.db.close_current_thread()
        self.assertNotIn(conn1, self.db._all_conns)

        # 2) Spawn transient threads that do NOT call close_current_thread
        def transient_worker(i: int) -> None:
            self.accounts.upsert_account({"email": f"th_{i}@icloud.com", "group": "G", "status": "ok"})

        threads = [threading.Thread(target=transient_worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        del threads
        gc.collect()

        # Next connect() reaps exited worker connections automatically
        self.db.close_current_thread()
        self.db.connect()
        # Only current thread's connection should remain
        self.assertEqual(len(self.db._all_conns), 1)
        self.assertEqual(self.accounts.get_stats()["total"], 6)

    def test_maintenance_lock_waits_for_inflight_read_and_blocks_new_reads(self) -> None:
        self.accounts.upsert_account({"email": "m@icloud.com", "group": "G", "status": "ok"})

        read_entered = threading.Event()
        release_read = threading.Event()
        maint_entered = threading.Event()
        maint_released = threading.Event()
        blocked_read_done = threading.Event()
        events: list[str] = []

        def inflight_reader() -> None:
            with self.db.read() as conn:
                events.append("read_start")
                read_entered.set()
                conn.execute("SELECT COUNT(*) FROM accounts").fetchone()
                release_read.wait(timeout=3.0)
                events.append("read_end")
            self.db.close_current_thread()

        def maintainer() -> None:
            read_entered.wait(timeout=3.0)
            with self.db.maintenance_lock(timeout=5.0):
                events.append("maint_start")
                maint_entered.set()
                time.sleep(0.15)
                events.append("maint_end")
            maint_released.set()

        def blocked_reader() -> None:
            maint_entered.wait(timeout=3.0)
            with self.db.read() as conn:
                events.append("blocked_read_after_maint")
                conn.execute("SELECT COUNT(*) FROM accounts").fetchone()
            self.db.close_current_thread()
            blocked_read_done.set()

        t_r1 = threading.Thread(target=inflight_reader)
        t_m = threading.Thread(target=maintainer)
        t_r2 = threading.Thread(target=blocked_reader)
        t_r1.start()
        t_m.start()
        self.assertTrue(read_entered.wait(timeout=2.0))
        time.sleep(0.08)
        # Maintenance must still be waiting while read_1 is active
        self.assertFalse(maint_entered.is_set())
        release_read.set()
        t_r2.start()

        t_r1.join(timeout=3.0)
        t_m.join(timeout=3.0)
        t_r2.join(timeout=3.0)
        self.assertTrue(maint_released.is_set())
        self.assertTrue(blocked_read_done.is_set())

        # Strict ordering: read_end < maint_start < maint_end < blocked_read_after_maint
        self.assertLess(events.index("read_end"), events.index("maint_start"))
        self.assertLess(events.index("maint_end"), events.index("blocked_read_after_maint"))

    def test_reentrant_write_tx_and_rollback(self) -> None:
        with self.db.write_tx():
            self.accounts.upsert_account({"email": "nest1@icloud.com", "group": "G"})
            with self.db.write_tx():
                self.accounts.upsert_account({"email": "nest2@icloud.com", "group": "G"})
        self.assertEqual(self.accounts.get_stats()["total"], 2)

        with self.assertRaises(RuntimeError):
            with self.db.write_tx():
                self.accounts.upsert_account({"email": "rollback@icloud.com", "group": "G"})
                raise RuntimeError("abort nested tx")
        self.assertIsNone(self.accounts.get_account("rollback@icloud.com"))

    def test_legacy_db_schema_migration_backfills_materialized_columns(self) -> None:
        legacy_path = self.root / "legacy_old.db"
        raw_conn = sqlite3.connect(str(legacy_path))
        raw_conn.executescript(
            """
            CREATE TABLE accounts (
                email TEXT PRIMARY KEY COLLATE NOCASE,
                account_type TEXT NOT NULL DEFAULT 'free',
                group_name TEXT NOT NULL DEFAULT '未分组',
                status TEXT NOT NULL DEFAULT '',
                last_activity TEXT NOT NULL DEFAULT '',
                raw TEXT NOT NULL DEFAULT '',
                mail_password TEXT NOT NULL DEFAULT '',
                client_id TEXT NOT NULL DEFAULT '',
                refresh_token TEXT NOT NULL DEFAULT '',
                mail_api_url TEXT NOT NULL DEFAULT '',
                openai_password TEXT NOT NULL DEFAULT '',
                openai_mfa_enabled INTEGER NOT NULL DEFAULT 0,
                openai_mfa_method TEXT NOT NULL DEFAULT '',
                openai_totp_secret TEXT NOT NULL DEFAULT '',
                openai_rt TEXT NOT NULL DEFAULT '',
                auth_phone_number TEXT NOT NULL DEFAULT '',
                auth_phone_sms_url TEXT NOT NULL DEFAULT '',
                link_attempt_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE account_sessions (
                email TEXT PRIMARY KEY COLLATE NOCASE,
                access_token TEXT NOT NULL DEFAULT '',
                token_exp INTEGER NOT NULL DEFAULT 0,
                session_json TEXT NOT NULL DEFAULT '',
                storage_state_json TEXT NOT NULL DEFAULT '',
                liveness_status TEXT NOT NULL DEFAULT '',
                promo_json TEXT NOT NULL DEFAULT '{}',
                trial_json TEXT NOT NULL DEFAULT '{}',
                paylink_url TEXT NOT NULL DEFAULT '',
                paylink_mode TEXT NOT NULL DEFAULT '',
                extra_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            INSERT INTO accounts (email, created_at, updated_at) VALUES ('elig@icloud.com', '2026-01-01', '2026-01-01');
            INSERT INTO accounts (email, created_at, updated_at) VALUES ('noelig@icloud.com', '2026-01-01', '2026-01-01');
            INSERT INTO account_sessions (email, access_token, promo_json, updated_at)
            VALUES ('elig@icloud.com', 'tok-1', '{"promo_eligible":true}', '2026-01-01');
            INSERT INTO account_sessions (email, access_token, promo_json, updated_at)
            VALUES ('noelig@icloud.com', '', '{"promo_eligible":false}', '2026-01-01');
            """
        )
        raw_conn.commit()
        raw_conn.close()

        migrated_db = WorkbenchDB(legacy_path)
        try:
            repo = AccountsRepo(migrated_db)
            stats = repo.get_stats()
            self.assertEqual(stats["with_session"], 1)
            self.assertEqual(stats["trial_eligible"], 1)
            self.assertEqual([x["email"] for x in repo.query_accounts(promo_filter="eligible")["items"]], ["elig@icloud.com"])
            self.assertEqual([x["email"] for x in repo.query_accounts(promo_filter="not_eligible")["items"]], ["noelig@icloud.com"])
        finally:
            migrated_db.close_all()


class TestAsyncLogsTasksRedactionAndBackupGovernance(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = WorkbenchDB(self.root / "storage_gov.db")
        self.accounts = AccountsRepo(self.db)
        self.tasks = TasksRepo(self.db)
        self.logs = LogsRepo(self.db, max_rows=1000, batch_size=16, flush_interval=0.05)
        self.backups = SQLiteBackupManager(
            self.db,
            self.root / "backups",
            max_keep=10,
            max_total_bytes=100 * 1024 * 1024,
            pre_cleanup_debounce_seconds=60.0,
        )

    def tearDown(self) -> None:
        self.logs.close()
        self.db.close_all()
        self._tmp.cleanup()

    def test_async_logs_repo_batching_flush_list_and_clear_consistency(self) -> None:
        now = time.time()
        for i in range(120):
            self.logs.append_log(
                ts="12:00:00",
                epoch=now + i * 0.001,
                level="error" if i % 10 == 0 else "info",
                task_id="t-batch",
                email=f"u{i}@icloud.com",
                message=f"log message #{i}",
            )

        # list_logs / query_logs must auto-flush so all 120 rows are immediately visible
        items = self.logs.list_logs(task_id="t-batch", limit=500)
        self.assertEqual(len(items), 120)
        self.assertEqual(items[0]["data"]["message"], "log message #0")
        self.assertEqual(items[-1]["data"]["message"], "log message #119")

        # clear_logs flushes first and deletes cleanly
        deleted = self.logs.clear_logs(task_id="t-batch")
        self.assertEqual(deleted, 120)
        self.assertEqual(self.logs.query_logs(task_id="t-batch"), [])

    def test_create_task_redacts_secrets_in_db_without_mutating_caller_config(self) -> None:
        caller_cfg = {
            "password": "RawPassword!1",
            "new_password": "NewPassword!2",
            "current_password": "OldPassword!3",
            "openai_totp_secret": "JBSWY3DPEHPK3PXP",
            "hero_sms_api_key": "hero-key-xyz",
            "access_token": "eyJ.secret.jwt",
            "local_proxy": "http://proxyuser:proxypass@127.0.0.1:7890",
            "dynamic_proxy": "socks5://alice:s3cr3t@10.0.0.2:1080",
            "allow_cookie_refresh": False,
            "pool_key": "dynamic_proxies",
            "steps": [
                {
                    "id": "password_update",
                    "enabled": True,
                    "config": {
                        "new_password": "StepPassword!9",
                        "allow_cookie_refresh": True,
                    },
                }
            ],
        }
        tid = self.tasks.create_task("password_update", ["a@icloud.com"], config=caller_cfg)

        # Caller's dict MUST stay untouched for TaskEngine runtime execution
        self.assertEqual(caller_cfg["password"], "RawPassword!1")
        self.assertEqual(caller_cfg["new_password"], "NewPassword!2")
        self.assertEqual(caller_cfg["local_proxy"], "http://proxyuser:proxypass@127.0.0.1:7890")
        self.assertEqual(caller_cfg["steps"][0]["config"]["new_password"], "StepPassword!9")

        # Persisted tasks.config_json must contain zero plaintext secrets
        with self.db.read() as conn:
            raw_json = str(conn.execute("SELECT config_json FROM tasks WHERE task_id = ?", (tid,)).fetchone()[0])
        for secret in ("RawPassword!1", "NewPassword!2", "OldPassword!3", "JBSWY3DPEHPK3PXP", "hero-key-xyz", "eyJ.secret.jwt", "proxyuser", "proxypass", "s3cr3t", "StepPassword!9"):
            self.assertNotIn(secret, raw_json)

        detail = self.tasks.get_task_detail(tid)
        saved_cfg = detail["config"]
        self.assertEqual(saved_cfg["new_password"], "***REDACTED***")
        self.assertEqual(saved_cfg["local_proxy"], "http://***:***@127.0.0.1:7890")
        self.assertEqual(saved_cfg["dynamic_proxy"], "socks5://***:***@10.0.0.2:1080")
        self.assertFalse(saved_cfg["allow_cookie_refresh"])
        self.assertEqual(saved_cfg["pool_key"], "dynamic_proxies")
        self.assertEqual(saved_cfg["steps"][0]["config"]["new_password"], "***REDACTED***")
        self.assertTrue(saved_cfg["steps"][0]["config"]["allow_cookie_refresh"])

    def test_backup_size_cap_pre_cleanup_debounce_and_task_retention(self) -> None:
        self.accounts.upsert_account({"email": "b@icloud.com", "group": "G", "status": "ok"})
        # Insert 10 finished tasks + 1 active running task
        for i in range(10):
            tid = self.tasks.create_task("liveness", ["b@icloud.com"], task_id=f"done-{i:02d}")
            self.tasks.update_task_status(tid, status="completed", finished=True)
        running_tid = self.tasks.create_task("liveness", ["b@icloud.com"], task_id="active-run")
        self.tasks.update_task_status(running_tid, status="running")

        # Put bloated historical session directly in DB
        bloated_ss = json.dumps(
            {
                "cookies": [{"name": "oai-did", "value": "d1"}],
                "origins": [{"origin": "https://chatgpt.com", "localStorage": [{"name": "statsig.cached.evaluations.x", "value": "A" * 50000}]}],
            }
        )
        with self.db.write_tx() as conn:
            conn.execute(
                "INSERT INTO account_sessions (email, access_token, storage_state_json, updated_at) VALUES (?, ?, ?, ?)",
                ("b@icloud.com", "at-1", bloated_ss, "2026-01-01"),
            )

        # First run_maintenance creates pre-cleanup snapshot, prunes old tasks keeping active, compacts sessions
        r1 = self.backups.run_maintenance(
            max_tasks=4,
            compact_sessions=True,
            vacuum=True,
            create_safety_backup=True,
        )
        self.assertTrue(r1["ok"])
        self.assertTrue(r1["safety_backup"])
        self.assertEqual(r1["sessions_compacted"], 1)
        self.assertGreater(r1["session_bytes_saved"], 40000)
        self.assertGreaterEqual(r1["tasks_pruned"], 6)
        # Running task must never be pruned
        self.assertIsNotNone(self.tasks.get_task_detail(running_tid))

        # Second run_maintenance within 60s reuses the same pre-cleanup snapshot (debounce)
        backups_before = len(self.backups.list_backups())
        r2 = self.backups.run_maintenance(
            max_tasks=4,
            compact_sessions=True,
            vacuum=False,
            create_safety_backup=True,
        )
        self.assertEqual(r2["safety_backup"], r1["safety_backup"])
        self.assertEqual(len(self.backups.list_backups()), backups_before)

        # Enforce total size cap (set tight cap so older backups get pruned while keeping newest 1)
        self.backups.max_total_bytes = 5000
        self.backups.create_backup(label="cap1", compress=False)
        self.backups.create_backup(label="cap2", compress=False)
        remaining = self.backups.list_backups()
        self.assertEqual(len(remaining), 1)
        self.assertIn("cap2", remaining[0].filename)


class TestSecurityPhoneVerifyAndImporterExporter(unittest.TestCase):
    def setUp(self) -> None:
        reset_hero_sms_caches()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = WorkbenchDB(self.root / "infra.db")
        self.accounts = AccountsRepo(self.db)

    def tearDown(self) -> None:
        reset_hero_sms_caches()
        self.db.close_all()
        self._tmp.cleanup()

    def test_security_resolve_fp_returns_valid_sticky_profile(self) -> None:
        # Mock fingerprint store to avoid touching workspace state_data/protocol_fingerprints.db
        fake_prof = {"ua": "Chrome/146", "accept_language": "en-US", "tls_impersonate": "chrome146"}
        with patch("workbench.protocol.security._fp_store") as mock_fp:
            mock_fp.resolve_sticky_profile_dict = Mock(return_value=(fake_prof, "did-1234"))
            prof, did = _resolve_fp("user@icloud.com", "http://127.0.0.1:7890")
        self.assertEqual(prof["ua"], "Chrome/146")
        self.assertEqual(did, "did-1234")
        mock_fp.resolve_sticky_profile_dict.assert_called_once_with(email="user@icloud.com")

    def test_security_verify_phone_passes_stop_event_and_defers_409_cancel(self) -> None:
        stop_ev = threading.Event()

        class _FakeCookies:
            def set(self, *a, **kw):
                pass

        class _FakeResp:
            def __init__(self, code: int, payload=None, headers=None, text=""):
                self.status_code = code
                self._payload = payload
                self.headers = headers or {}
                self.text = text or (json.dumps(payload) if payload is not None else "")

            def json(self):
                if self._payload is None:
                    raise ValueError("no json")
                return self._payload

        class _FakeHttp:
            def __init__(self):
                self.cookies = _FakeCookies()
                self.headers = {"user-agent": "TestChrome/146"}
                self.send_calls = 0

            def get(self, url, **kw):
                if url.endswith("/codex/device"):
                    return _FakeResp(302, headers={"Location": "https://auth.openai.com/add-phone"})
                return _FakeResp(200, text="<html>add-phone</html>")

            def post(self, url, data=None, **kw):
                if url.endswith("/add-phone/send"):
                    self.send_calls += 1
                    if self.send_calls == 1:
                        return _FakeResp(400, {"error": {"message": "bad_phone"}})
                    return _FakeResp(200, {"continue_url": "https://auth.openai.com/phone-verification"})
                if url.endswith("/phone-otp/validate"):
                    return _FakeResp(200, {"continue_url": "https://auth.openai.com/workspace"})
                return _FakeResp(404, {})

            def close(self):
                pass

        cfg = HeroSmsConfig(api_key="sec-key", auto_lowest_price=False, prefer_country_lowest_tier=False)
        client = get_hero_sms_client("sec-key")
        resp_409 = requests.Response()
        resp_409.status_code = 409
        act1 = Activation("a-fail", "+55119990001", "dr", 73, 0.05, created_at=time.time() - 10.0)
        act2 = Activation("a-ok", "+55119990002", "dr", 73, 0.05, created_at=time.time() - 10.0)
        client.activations["a-fail"] = act1
        client.activations["a-ok"] = act2

        seen_stop_events: list[threading.Event | None] = []

        def fake_wait(act_id, timeout=180, interval=5, stop_event=None):
            seen_stop_events.append(stop_event)
            return "778899"

        client.get_number_v2 = Mock(side_effect=[act1, act2])
        client.wait_for_code = Mock(side_effect=fake_wait)
        client.finish_activation = Mock(return_value=True)

        provider = HeroSmsPhoneProvider(cfg, client=client)
        acct = MailAccount("ph@icloud.com", "", "", "", "ph@icloud.com")
        with patch("workbench.protocol.security._resolve_fp", return_value=({}, "did-1")):
            res = verify_phone_via_protocol(
                account=acct,
                storage_state_json=json.dumps({"cookies": [{"name": "oai-did", "value": "d1", "domain": ".openai.com"}]}),
                phone_provider=provider,
                stop_event=stop_ev,
                allow_protocol_relogin=False,
                session_factory=lambda *a, **kw: _FakeHttp(),
            )

        self.assertEqual(res["phone_status"], "verified")
        self.assertEqual(res["phone_number"], "+55119990002")
        self.assertEqual(seen_stop_events, [stop_ev])
        self.assertIn("a-fail", _DELAYED_CANCEL_QUEUE.pending_ids())
        client.finish_activation.assert_called_once_with("a-ok")

    def test_phone_verify_mixin_always_cancels_on_failure_and_finishes_on_success(self) -> None:
        class _DummyWorker(PhoneVerifyMixin):
            def __init__(self, provider):
                self.phone_provider = provider
                self.active_register_phone = None
                self.logs: list[str] = []

            def log(self, msg):
                self.logs.append(str(msg))

            def _record_registration_stage(self, stage):
                pass

            def _has_register_phone_number_form(self, page):
                return True

            def _select_phone_country(self, page, dial):
                return True

            def _fill_register_phone_number(self, page, local):
                return True

            def _select_sms_delivery_method(self, page):
                return True

            def _sync_register_phone_number(self, page, full):
                return True

            def _send_register_phone_code_api(self, page, full):
                return True

            def _submit_register_phone_code(self, page, code):
                return True

            def _reset_phone_registration_for_next_number(self, page):
                return True

        class _TrackingProvider:
            def __init__(self, numbers, codes):
                self.numbers = list(numbers)
                self.codes = list(codes)
                self.idx = 0
                self.cancelled: list[str] = []
                self.finished: list[str] = []

            def next(self):
                if self.idx >= len(self.numbers):
                    return None
                n = self.numbers[self.idx]
                self.idx += 1
                return SimpleNamespace(number=n, activation_id=f"id-{self.idx}")

            def wait_for_code(self, activation, timeout=90):
                i = int(activation.activation_id.split("-")[1]) - 1
                return self.codes[i]

            def cancel(self, activation):
                self.cancelled.append(activation.activation_id)

            def finish(self, activation):
                self.finished.append(activation.activation_id)

        fake_page = SimpleNamespace(url="https://auth.openai.com/add-phone", wait_for_load_state=lambda *a, **kw: None)

        # Case 1: Fail early on country switch -> must cancel; fail on empty SMS -> must cancel; 3rd succeeds -> must finish
        prov = _TrackingProvider(["+12025550101", "+12025550102", "+12025550103"], ["111111", "", "333333"])
        worker = _DummyWorker(prov)
        country_results = iter([False, True, True])
        worker._select_phone_country = lambda page, dial: next(country_results)

        self.assertTrue(worker._handle_phone_continue_if_visible(fake_page))
        self.assertEqual(prov.cancelled, ["id-1", "id-2"])
        self.assertEqual(prov.finished, ["id-3"])

        # Case 2: _submit_register_phone_code does NOT double-submit or unconditionally return True
        class _RealSubmitWorker(PhoneVerifyMixin):
            def __init__(self):
                self.logs: list[str] = []

            def log(self, msg):
                self.logs.append(str(msg))

        w2 = _RealSubmitWorker()
        w2._click_continue = Mock(return_value=True)
        w2._validate_register_phone_code_api = Mock(return_value=True)
        w2._register_phone_code_inputs = Mock(return_value=[Mock()])
        w2._force_fill_locator = Mock(return_value=True)
        w2._wait_after_register_phone_code_submit = Mock(return_value=True)

        # API succeeds -> single API submission, no UI click_continue
        self.assertTrue(w2._submit_register_phone_code(fake_page, "123456"))
        w2._validate_register_phone_code_api.assert_called_once()
        w2._click_continue.assert_not_called()

        # API explicitly rejects code with HTTP 400 -> returns False, no UI double-submit
        w2._validate_register_phone_code_api = Mock(side_effect=RuntimeError("PhoneOtpValidate 接口失败: HTTP 400 invalid"))
        self.assertFalse(w2._submit_register_phone_code(fake_page, "000000"))
        w2._click_continue.assert_not_called()

        # API unavailable (HTTP 404) -> falls back to UI and returns False if still stuck on code page
        w2._validate_register_phone_code_api = Mock(side_effect=RuntimeError("PhoneOtpValidate 接口失败: HTTP 404"))
        w2._wait_after_register_phone_code_submit = Mock(side_effect=RuntimeError("still on phone-verification"))
        self.assertFalse(w2._submit_register_phone_code(fake_page, "123456"))
        w2._click_continue.assert_called_once()

    def test_split_emails_preview_modes_limit_and_suffix(self) -> None:
        dot_lines = split_emails_preview("abcd@gmail.com\n\n", mode="dot", limit=5)
        self.assertEqual(len(dot_lines), 5)
        self.assertEqual(dot_lines[0], "abcd@gmail.com")
        self.assertTrue(any("." in line.split("@")[0] for line in dot_lines[1:]))

        plus_lines = split_emails_preview("user@outlook.com----pw----cid----rt", mode="plus", limit=4, suffix="vip")
        self.assertEqual(len(plus_lines), 4)
        self.assertIn("user+vip1@outlook.com----pw----cid----rt", plus_lines)
        self.assertIn("user+vip3@outlook.com----pw----cid----rt", plus_lines)

        both_lines = split_emails_preview("ab@gmail.com", mode="both", limit=5, suffix="mix")
        self.assertEqual(len(both_lines), 5)
        self.assertIn("a.b@gmail.com", both_lines)
        self.assertTrue(any("+mix" in line for line in both_lines))

        self.assertEqual(split_emails_preview("   \n  "), [])

    def test_importer_batch_transaction_and_exporter_selective_loading(self) -> None:
        imp = import_accounts_from_text(
            self.accounts,
            "a1@icloud.com----Pass1----JBSWY3DPEHPK3PXP\n"
            "a2@icloud.com----Pass2----JBSWY3DPEHPK3PXP\n"
            "a3@outlook.com----mpw----cid----rt\n",
        )
        self.assertEqual(imp["imported_accounts"], 3)

        sess_imp = import_sessions_from_text(
            self.accounts,
            json.dumps(
                [
                    {"email": "a1@icloud.com", "access_token": "tok-1"},
                    {"email": "new_sess@icloud.com", "access_token": "tok-new"},
                ]
            ),
        )
        self.assertEqual(sess_imp["imported_sessions"], 2)
        self.assertEqual(sess_imp["created_accounts"], 1)

        # Exporting credentials (no session required) with selected emails must NOT touch session queries or full account scan
        with (
            patch.object(AccountsRepo, "list_all_accounts", side_effect=AssertionError("should not full-scan accounts")),
            patch.object(AccountsRepo, "list_all_sessions", side_effect=AssertionError("should not load sessions")),
            patch.object(AccountsRepo, "get_sessions_by_emails", side_effect=AssertionError("should not load sessions")),
        ):
            bundle = build_export_bundle(self.db, "credentials", emails=["a1@icloud.com"])
        self.assertEqual(bundle["count"], 1)
        self.assertIn("a1@icloud.com----Pass1----JBSWY3DPEHPK3PXP", bundle["content"])

        # Exporting sessions with selected emails must use get_sessions_by_emails, not list_all_sessions
        with patch.object(AccountsRepo, "list_all_sessions", side_effect=AssertionError("should not full-scan sessions")):
            sb = build_export_bundle(self.db, "at_emails", emails=["a1@icloud.com", "a2@icloud.com"])
        self.assertEqual(sb["count"], 1)
        self.assertEqual(sb["content"].strip(), "a1@icloud.com")

    def test_account_io_sub2api_reads_chatgpt_user_id_from_id_token_fallback(self) -> None:
        # access_token lacks chatgpt_user_id, id_token provides it under https://api.openai.com/auth
        access_tok = _make_jwt(
            {
                "sub": "sub-fallback",
                "https://api.openai.com/auth": {"chatgpt_account_id": "acct-1", "chatgpt_plan_type": "plus"},
                "https://api.openai.com/profile": {"email": "sub2@icloud.com"},
            }
        )
        id_tok = _make_jwt(
            {
                "email": "sub2@icloud.com",
                "https://api.openai.com/auth": {"chatgpt_user_id": "user-from-id-token"},
            }
        )
        rec = account_io.build_sub2api_account(
            {
                "email": "sub2@icloud.com",
                "access_token": access_tok,
                "id_token": id_tok,
                "refresh_token": "rt-1",
            }
        )
        self.assertEqual(rec["credentials"]["chatgpt_user_id"], "user-from-id-token")


if __name__ == "__main__":
    unittest.main()
