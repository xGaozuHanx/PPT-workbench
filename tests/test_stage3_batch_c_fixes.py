"""Regression tests for Stage 3 (Batch C) stability, storage, concurrency, and resource fixes."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.app_models import MailAccount
from adapters.openai_auth import OpenAIJsonAuthFlow
from adapters.proxy_core import ProxyChainServer
from adapters.rebind_service import RebindProtocolClient
from engines.register_worker_pkg.security_browser import SecurityBrowserMixin
from core.task_control import TaskCancelledError
from workbench.api.context import WorkbenchRuntime
from workbench.jobs.event_bus import EventBus
from workbench.storage.session_codec import _rehydrate_session_row, _split_session_payload


class Stage3BatchCFixesTests(unittest.TestCase):
    def test_sqlite_indexes_plus_stats_nocase_and_session_codec_bugs(self):
        with tempfile.TemporaryDirectory() as td:
            rt = WorkbenchRuntime(db_path=Path(td) / "wb.db", auto_migrate_legacy=False)
            try:
                # 1) Indexes created cleanly inside atomic migration
                with rt.db.read() as conn:
                    idxs = {
                        str(r[1])
                        for r in conn.execute("PRAGMA index_list(account_sessions)").fetchall()
                    }
                    t_idxs = {
                        str(r[1])
                        for r in conn.execute("PRAGMA index_list(task_items)").fetchall()
                    }
                self.assertIn("idx_sessions_iq_status", idxs)
                self.assertIn("idx_task_items_email", t_idxs)

                # 2) COLLATE NOCASE on IN ('plus', 'pro') counts mixed-case Plus/PRO accounts
                rt.accounts.upsert_account(
                    MailAccount(email="p1@example.test", password="pw", client_id="", refresh_token="", raw="", account_type="Plus")
                )
                rt.accounts.upsert_account(
                    MailAccount(email="p2@example.test", password="pw", client_id="", refresh_token="", raw="", account_type="PRO")
                )
                stats = rt.accounts.get_stats()
                self.assertEqual(stats["plus_accounts"], 2)

                # 3) Empty account_liveness dict must NOT pollute liveness_status with literal "None"
                cols = _split_session_payload({"account_liveness": {}, "promo_eligible": True})
                self.assertEqual(cols["liveness_status"], "")
                self.assertNotIn("promo_eligible", json.loads(cols["extra_json"]))

                # 4) Structured promo_json overrides stale duplicate key in extra_json on rehydrate
                rt.accounts.upsert_session("p1@example.test", {"access_token": "tok1", "promo_eligible": True})
                with rt.db.write_tx() as conn:
                    conn.execute(
                        """
                        UPDATE account_sessions
                           SET extra_json = ?, promo_json = ?
                         WHERE email = ?
                        """,
                        (
                            json.dumps({"promo_eligible": True}),
                            json.dumps({"promo_eligible": False}),
                            "p1@example.test",
                        ),
                    )
                sess = rt.accounts.get_session("p1@example.test")
                self.assertIsNotNone(sess)
                self.assertIs(sess["promo_eligible"], False)
            finally:
                rt.close()

    def test_event_bus_monotonic_seq_under_concurrency_and_logs_queue_bounded(self):
        bus = EventBus(max_history=500)
        barrier = threading.Barrier(4)

        def _pub(worker_idx: int):
            barrier.wait()
            for i in range(50):
                bus.publish("ping", {"w": worker_idx, "i": i})

        threads = [threading.Thread(target=_pub, args=(w,)) for w in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        hist = list(bus._history)
        seqs = [int(ev["seq"]) for ev in hist]
        self.assertEqual(len(seqs), 200)
        self.assertEqual(seqs, sorted(seqs))

        with tempfile.TemporaryDirectory() as td:
            rt = WorkbenchRuntime(db_path=Path(td) / "wb.db", auto_migrate_legacy=False)
            try:
                self.assertEqual(rt.logs._queue.maxlen, 10000)
            finally:
                rt.close()

    def test_rebind_concurrency_clamped_to_one_and_protocol_limit_respected(self):
        with tempfile.TemporaryDirectory() as td:
            rt = WorkbenchRuntime(db_path=Path(td) / "wb.db", auto_migrate_legacy=False)
            try:
                rt.engine.protocol_limit = 3
                with patch.object(rt.engine, "_run_batch"):
                    t_rebind = rt.engine.submit_task(
                        "rebind",
                        ["a@example.test", "b@example.test", "c@example.test"],
                        config={"concurrency": 8},
                    )
                    self.assertEqual(t_rebind["config"]["concurrency"], 1)

                    t_proto = rt.engine.submit_task(
                        "liveness",
                        ["a@example.test", "b@example.test", "c@example.test", "d@example.test"],
                        config={"concurrency": 8},
                    )
                    self.assertEqual(t_proto["config"]["concurrency"], 3)
            finally:
                rt.close()

    def test_rt_keeper_run_once_prevents_concurrent_duplicate_submit(self):
        with tempfile.TemporaryDirectory() as td:
            rt = WorkbenchRuntime(db_path=Path(td) / "wb.db", auto_migrate_legacy=False)
            try:
                rt.accounts.upsert_account(
                    MailAccount(
                        email="rt1@example.test",
                        password="pw",
                        client_id="",
                        refresh_token="",
                        raw="",
                        openai_rt="rt_valid_1234567890",
                    )
                )
                submit_calls = []
                gate = threading.Event()

                def slow_find_due(*_a, **_kw):
                    gate.wait(timeout=1.0)
                    return ["rt1@example.test"], 1

                def fake_submit(kind, emails, config=None):
                    submit_calls.append((kind, list(emails)))
                    return {"task_id": f"rt_refresh-{len(submit_calls)}"}

                rt.rt_keeper.find_due_emails = slow_find_due
                rt.engine.submit_task = fake_submit

                results = []
                t1 = threading.Thread(target=lambda: results.append(rt.rt_keeper.run_once(force=True)))
                t2 = threading.Thread(target=lambda: results.append(rt.rt_keeper.run_once(force=True)))
                t1.start()
                time.sleep(0.05)
                t2.start()
                time.sleep(0.05)
                gate.set()
                t1.join(timeout=3.0)
                t2.join(timeout=3.0)

                self.assertEqual(len(submit_calls), 1)
                self.assertEqual(sum(1 for r in results if r.get("triggered")), 1)
            finally:
                rt.close()

    def test_proxy_chain_closes_upstream_on_pre_relay_failure(self):
        server = ProxyChainServer("", "", lambda _m: None)
        fake_client = MagicMock()
        fake_client.recv.return_value = b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n"
        fake_client.sendall.side_effect = OSError("client disconnected before relay")
        fake_upstream = MagicMock()

        with patch.object(server, "_open_chain_to_target", return_value=fake_upstream):
            server._handle_client(fake_client)

        fake_upstream.close.assert_called_once()
        fake_client.close.assert_called_once()

    def test_rebind_client_and_openai_auth_close_and_cookie_boundary(self):
        fake_sess = MagicMock()
        with RebindProtocolClient("eyJhbGciOiJub25lIn0.e30.sig", "{}", session=fake_sess) as client:
            self.assertIs(client.session, fake_sess)
        fake_sess.close.assert_called_once()

        acct = MailAccount(email="o@example.test", password="pw", client_id="", refresh_token="", raw="")
        with OpenAIJsonAuthFlow(acct, lambda _m: None) as flow:
            self.assertFalse(flow.session.trust_env)
            flow.session.cookies.set("oai-did", "real-val", domain=".openai.com")
            self.assertEqual(flow._read_cookie("https://auth.openai.com/x", "oai-did"), "real-val")
            self.assertEqual(flow._read_cookie("https://evilopenai.com/x", "oai-did"), "")

    def test_security_browser_propagates_task_cancelled_error(self):
        class DummySec(SecurityBrowserMixin):
            def __init__(self):
                self.account = MailAccount(email="s@example.test", password="pw", client_id="", refresh_token="", raw="")
                self.log = lambda _m: None
                self.stop_event = threading.Event()
                self.register_proxy = None

            def _prepare_fingerprint_for_proxy(self, *_a, **_kw):
                pass

            def _log_browser_proxy_status(self, *_a, **_kw):
                pass

            def _has_chatgpt_session(self, *_a, **_kw):
                return True

            def _new_browser_context(self, _p, _proxy, *_a, **_kw):
                return MagicMock(), MagicMock()

            def _set_openai_password(self, *_a, **_kw):
                raise TaskCancelledError("stopped by user")

            def _close_browser(self, *_a, **_kw):
                pass

        dummy = DummySec()
        fake_cm = MagicMock()
        fake_cm.__enter__.return_value = MagicMock()
        with patch("engines.register_worker.sync_playwright", return_value=fake_cm):
            with self.assertRaises(TaskCancelledError):
                dummy.configure_account_security_from_saved_session(
                    json.dumps({"cookies": [{"name": "a", "value": "b", "domain": ".chatgpt.com", "path": "/"}]}),
                    new_password="NewStrongPassword!123",
                )


if __name__ == "__main__":
    unittest.main()
