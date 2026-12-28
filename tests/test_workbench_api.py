from __future__ import annotations

import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from workbench.api import WorkbenchRuntime, create_app


class WorkbenchApiAndEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.runtime = WorkbenchRuntime(
            db_path=self.root / "api_test.db",
            auto_migrate_legacy=False,
        )
        self.app = create_app(self.runtime, web_dist_dir=self.root / "no_dist")
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.runtime.close()
        self._tmp.cleanup()

    def test_health_settings_paylink_modes_and_totp_tool(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])

        r_set = self.client.put("/api/settings", json={"values": {"local_proxy": "http://127.0.0.1:7890", "auth_concurrency": 6}})
        self.assertEqual(r_set.status_code, 200)
        self.assertEqual(self.client.get("/api/settings").json()["values"]["auth_concurrency"], 6)

        r_totp = self.client.post("/api/tools/totp-batch", json={"text": "a@icloud.com----pw----JBSWY3DPEHPK3PXP"})
        self.assertEqual(r_totp.status_code, 200)
        items = r_totp.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["ok"])
        self.assertEqual(len(items[0]["code"]), 6)

    def test_static_js_assets_served_with_javascript_mime_type(self):
        dist = self.root / "fake_dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text('<script type="module" src="/assets/app.js"></script>', encoding="utf-8")
        (dist / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
        app2 = create_app(self.runtime, web_dist_dir=dist)
        with TestClient(app2) as c2:
            r_js = c2.get("/assets/app.js")
            self.assertEqual(r_js.status_code, 200)
            self.assertIn("javascript", str(r_js.headers.get("content-type") or "").lower())

    def test_accounts_import_filter_detail_patch_export_delete(self):
        r_imp = self.client.post(
            "/api/accounts/import",
            json={
                "text": "u1@icloud.com----http://127.0.0.1:8665/api/messages?to=u1@icloud.com\nu2@outlook.com----pw----cid----rt\n",
            },
        )
        self.assertEqual(r_imp.status_code, 200)
        self.assertEqual(r_imp.json()["imported_accounts"], 2)

        r_list = self.client.get("/api/accounts?group=iCloud")
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(r_list.json()["total"], 1)
        self.assertEqual(r_list.json()["items"][0]["email"], "u1@icloud.com")

        r_patch = self.client.patch(
            "/api/accounts/u1@icloud.com",
            json={"openai_password": "SecretPassword!123", "openai_totp_secret": "JBSWY3DPEHPK3PXP", "status": "MFA已开通"},
        )
        self.assertEqual(r_patch.status_code, 200)

        # Masked detail omits password/secret
        r_det = self.client.get("/api/accounts/u1@icloud.com")
        self.assertEqual(r_det.status_code, 200)
        self.assertNotIn("openai_password", r_det.json())
        self.assertTrue(r_det.json()["has_openai_password"])

        # Reveal=true exposes credentials
        r_rev = self.client.get("/api/accounts/u1@icloud.com?reveal=true")
        self.assertEqual(r_rev.json()["openai_password"], "SecretPassword!123")
        self.assertEqual(r_rev.json()["openai_totp_secret"], "JBSWY3DPEHPK3PXP")

        # Session AT / session_json / storage_state_json are masked by default and returned on reveal=true
        self.runtime.accounts.upsert_session(
            "u1@icloud.com",
            {
                "access_token": "eyJ.fake.access.token",
                "session_json": '{"accessToken":"eyJ.fake.access.token","user":{"email":"u1@icloud.com"}}',
                "storage_state_json": '{"cookies":[{"name":"__Secure-next-auth.session-token","value":"abc"}]}',
            },
        )
        r_masked = self.client.get("/api/accounts/u1@icloud.com").json()
        self.assertTrue(r_masked["has_access_token"])
        self.assertTrue(r_masked["has_session_json"])
        self.assertTrue(r_masked["has_storage_state"])
        self.assertNotIn("access_token", r_masked)
        self.assertNotIn("session_json", r_masked)
        self.assertNotIn("storage_state_json", r_masked)

        r_revealed = self.client.get("/api/accounts/u1@icloud.com?reveal=true").json()
        self.assertEqual(r_revealed["access_token"], "eyJ.fake.access.token")
        self.assertIn('"accessToken":"eyJ.fake.access.token"', r_revealed["session_json"])
        self.assertIn("__Secure-next-auth.session-token", r_revealed["storage_state_json"])

        # Export text + download
        r_exp = self.client.post("/api/accounts/export", json={"format": "credentials", "emails": ["u1@icloud.com"]})
        self.assertEqual(r_exp.status_code, 200)
        self.assertIn("u1@icloud.com----SecretPassword!123----JBSWY3DPEHPK3PXP", r_exp.json()["content"])

        r_dl = self.client.post("/api/accounts/export?download=true", json={"format": "credentials"})
        self.assertEqual(r_dl.status_code, 200)
        self.assertIn("attachment;", r_dl.headers["content-disposition"])

        # Group + delete
        r_grp = self.client.post("/api/accounts/batch-group", json={"emails": ["u2@outlook.com"], "group": "VIP"})
        self.assertEqual(r_grp.json()["updated"], 1)
        r_del = self.client.post("/api/accounts/batch-delete", json={"emails": ["u2@outlook.com"]})
        self.assertEqual(r_del.json()["deleted"], 1)
        self.assertEqual(self.client.get("/api/accounts").json()["total"], 1)

    def test_engine_runs_multiple_tasks_concurrently_and_supports_single_task_cancel(self):
        self.client.post(
            "/api/accounts/import",
            json={"text": "a@icloud.com\nb@icloud.com\nc@icloud.com\nd@icloud.com\n"},
        )
        barrier = threading.Barrier(2, timeout=3.0)
        cancel_gate = threading.Event()

        def fast_login(acct, _sess, _cfg, _stop, log):
            log("parallel login running")
            barrier.wait()
            return {"message": f"logged in {acct.email}"}

        def slow_mfa(acct, _sess, _cfg, stop_event, log):
            log("mfa waiting")
            if acct.email == "b@icloud.com":
                barrier.wait()
                cancel_gate.set()
            # Block deterministically on stop_event instead of polling with time.sleep
            if stop_event.wait(timeout=2.0):
                from core.task_control import TaskCancelledError
                raise TaskCancelledError()
            return {"message": "done"}

        self.runtime.engine.register_handler("protocol_login", fast_login)
        self.runtime.engine.register_handler("protocol_mfa", slow_mfa)

        # Submit TWO different tasks concurrently (proves no global self.running lock!)
        t1 = self.client.post("/api/tasks/protocol_login", json={"emails": ["a@icloud.com"], "config": {"concurrency": 1}}).json()
        t2 = self.client.post("/api/tasks/protocol_mfa", json={"emails": ["b@icloud.com", "c@icloud.com"], "config": {"concurrency": 1}}).json()

        self.assertTrue(cancel_gate.wait(3.0), "Both concurrent tasks should have executed in parallel")
        # Cancel only task 2
        r_cancel = self.client.post(f"/api/tasks/{t2['task_id']}/cancel")
        self.assertTrue(r_cancel.json()["ok"])

        self.assertTrue(self.runtime.engine.wait_for_task_completion(t1["task_id"], timeout=5.0))
        self.assertTrue(self.runtime.engine.wait_for_task_completion(t2["task_id"], timeout=5.0))

        d1 = self.client.get(f"/api/tasks/{t1['task_id']}").json()
        d2 = self.client.get(f"/api/tasks/{t2['task_id']}").json()
        self.assertEqual(d1["status"], "completed")
        self.assertEqual(d1["succeeded"], 1)
        self.assertEqual(d2["status"], "cancelled")
        self.assertGreaterEqual(d2["cancelled"], 1)

        logs = self.client.get(f"/api/logs?task_id={t1['task_id']}").json()["items"]
        self.assertTrue(any("parallel login running" in x["data"]["message"] for x in logs))

    def test_matching_emails_endpoint_and_retry_failed_task(self):
        self.client.post(
            "/api/accounts/import",
            json={"text": "a1@icloud.com\na2@icloud.com\nb1@outlook.com\n"},
        )
        r_em = self.client.get("/api/accounts/emails?group=iCloud&sort_by=email&sort_dir=asc")
        self.assertEqual(r_em.status_code, 200)
        self.assertEqual(r_em.json()["emails"], ["a1@icloud.com", "a2@icloud.com"])
        self.assertEqual(r_em.json()["total"], 2)

        attempts: dict[str, int] = {}

        def flaky_handler(acct, _sess, _cfg, _stop, _log):
            attempts[acct.email] = attempts.get(acct.email, 0) + 1
            if acct.email == "a2@icloud.com" and attempts[acct.email] == 1:
                raise RuntimeError("transient error")
            return {"message": "ok"}

        self.runtime.engine.register_handler("liveness", flaky_handler)
        t1 = self.client.post("/api/tasks/liveness", json={"emails": ["a1@icloud.com", "a2@icloud.com"]}).json()
        self.assertTrue(self.runtime.engine.wait_for_task_completion(t1["task_id"], timeout=5.0))
        d1 = self.client.get(f"/api/tasks/{t1['task_id']}").json()
        self.assertEqual(d1["succeeded"], 1)
        self.assertEqual(d1["failed"], 1)

        r_retry = self.client.post(f"/api/tasks/{t1['task_id']}/retry-failed")
        self.assertEqual(r_retry.status_code, 200)
        t2 = r_retry.json()
        self.assertEqual(t2["total"], 1)
        self.assertTrue(self.runtime.engine.wait_for_task_completion(t2["task_id"], timeout=5.0))
        d2 = self.client.get(f"/api/tasks/{t2['task_id']}").json()
        self.assertEqual(d2["succeeded"], 1)
        self.assertEqual(d2["items"][0]["email"], "a2@icloud.com")
        self.assertEqual(attempts["a1@icloud.com"], 1)
        self.assertEqual(attempts["a2@icloud.com"], 2)

    def test_proxy_auto_rotate_retry_recovers_on_second_proxy(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from adapters.proxy_core import ProxyConfig

        self.client.post("/api/accounts/import", json={"text": "retry@icloud.com\n"})
        self.client.put(
            "/api/settings",
            json={"values": {"dynamic_proxies": "http://proxy-a.local:8001\nhttp://proxy-b.local:8002"}},
        )

        seen_proxies: list[str] = []

        @contextmanager
        def fake_open_chain(*, local_proxy="", dynamic_proxy="", use_pool=False, pool_key="dynamic_proxies", log=None):
            dp = self.runtime.proxies.next_dynamic(pool_key) if use_pool else dynamic_proxy
            yield ProxyConfig(local_proxy=local_proxy, dynamic_proxy=dp, chain_url="")

        def fake_liveness(account, session, *, proxy_url="", **_kwargs):
            seen_proxies.append(proxy_url)
            if len(seen_proxies) == 1:
                raise RuntimeError("curl: (35) TLS connect error")
            return {"status": "alive"}

        with (
            patch.object(self.runtime.proxies, "open_chain", side_effect=fake_open_chain),
            patch("workbench.jobs.engine.check_liveness_for_account", side_effect=fake_liveness),
        ):
            t = self.client.post(
                "/api/tasks/liveness",
                json={"emails": ["retry@icloud.com"], "config": {"use_proxy_pool": True, "proxy_retries": 2}},
            ).json()
            self.assertTrue(self.runtime.engine.wait_for_task_completion(t["task_id"], timeout=5.0))

        detail = self.client.get(f"/api/tasks/{t['task_id']}").json()
        self.assertEqual(detail["succeeded"], 1)
        self.assertEqual(seen_proxies, ["http://proxy-a.local:8001", "http://proxy-b.local:8002"])

    def test_interactive_rebind_code_submission_and_codex_auth_export(self):
        from unittest.mock import patch

        self.client.post("/api/accounts/import", json={"text": "old@icloud.com\n"})
        self.runtime.accounts.upsert_session("old@icloud.com", {"access_token": "eyJhbGciOiJub25lIn0.e30.sig"})

        # 1. Codex auth.json export
        fake_auth = {
            "auth_mode": "agent_identity",
            "agent_identity": {
                "agent_runtime_id": "rt_test_123",
                "agent_private_key": "fake_key",
                "account_id": "acct_1",
                "chatgpt_user_id": "user_1",
                "email": "old@icloud.com",
                "plan_type": "free",
                "chatgpt_account_is_fedramp": False,
            },
        }
        with patch("adapters.codex_agent.create_codex_agent_identity", return_value=fake_auth):
            r_codex = self.client.post(
                "/api/accounts/old@icloud.com/codex-auth",
                json={"mode": "agent_identity", "verify_task": False},
            )
            self.assertEqual(r_codex.status_code, 200)
            self.assertEqual(r_codex.json()["agent_runtime_id"], "rt_test_123")
            self.assertIn("old@icloud.com", r_codex.json()["content"])

        # 2. Interactive rebind with manual 6-digit code
        received_code: list[str] = []

        def fake_rebind(account, _sess, *, new_email, manual_code_provider=None, stage_callback=None, **_kwargs):
            if stage_callback:
                stage_callback("waiting_code", "等待验证码")
            code = manual_code_provider(new_email)
            received_code.append(code)
            return {
                "old_email": account.email,
                "new_email": new_email,
                "official_verified": True,
                "confirmation": "verified",
                "session_email": new_email,
                "session_update": {},
                "session_refresh_error": "",
                "eligibility_type": "ok",
            }

        sub_q = self.runtime.bus.subscribe()
        try:
            with patch("workbench.jobs.engine.run_protocol_rebind", side_effect=fake_rebind):
                r_rb = self.client.post(
                    "/api/accounts/old@icloud.com/rebind",
                    json={"new_email": "new@icloud.com", "rename_account": True},
                )
                self.assertEqual(r_rb.status_code, 200)
                tid = r_rb.json()["task_id"]

                # Wait deterministically for the code_required event emitted after _pending_codes is recorded
                code_required = False
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    try:
                        evt = sub_q.get(timeout=max(0.05, deadline - time.monotonic()))
                    except queue.Empty:
                        break
                    if evt.get("type") == "code_required" and (evt.get("data") or {}).get("task_id") == tid:
                        code_required = True
                        break
                self.assertTrue(code_required, "Expected code_required event for rebind task")
                pending = self.client.get("/api/tasks/pending-codes").json()["items"]
                self.assertTrue(any(p["task_id"] == tid and p["target_email"] == "new@icloud.com" for p in pending))

                r_sub = self.client.post(f"/api/tasks/{tid}/submit-code", json={"code": "654321"})
                self.assertEqual(r_sub.status_code, 200)
                self.assertTrue(self.runtime.engine.wait_for_task_completion(tid, timeout=5.0))
        finally:
            self.runtime.bus.unsubscribe(sub_q)

        self.assertEqual(received_code, ["654321"])
        self.assertEqual(self.client.get("/api/accounts/old@icloud.com").status_code, 404)
        new_det = self.client.get("/api/accounts/new@icloud.com").json()
        self.assertEqual(new_det["email"], "new@icloud.com")
        self.assertEqual(new_det["status"], "邮箱已换绑")

    def test_error_logs_persist_across_restart_and_diagnostic_export_redacts_secrets(self):
        self.client.post("/api/accounts/import", json={"text": "err@icloud.com\n"})

        def always_fail(acct, _sess, _cfg, _stop, log):
            log("starting step 1")
            raise RuntimeError("simulated upstream 502 error")

        self.runtime.engine.register_handler("password_update", always_fail)
        t = self.client.post(
            "/api/tasks/password_update",
            json={"emails": ["err@icloud.com"], "config": {"new_password": "SuperSecretPassword123!"}},
        ).json()
        tid = t["task_id"]
        self.assertTrue(self.runtime.engine.wait_for_task_completion(tid, timeout=5.0))

        # Close and reopen a brand-new WorkbenchRuntime against the same SQLite DB (simulating restart)
        self.client.close()
        self.runtime.close()
        self.runtime = WorkbenchRuntime(db_path=self.root / "api_test.db", auto_migrate_legacy=False)
        self.app = create_app(self.runtime, web_dist_dir=self.root / "no_dist")
        self.client = TestClient(self.app)

        err_logs = self.client.get(f"/api/logs?task_id={tid}&level=error").json()["items"]
        self.assertGreaterEqual(len(err_logs), 1)
        self.assertIn("simulated upstream 502 error", err_logs[0]["data"]["message"])

        diag = self.client.get(f"/api/logs/export?task_id={tid}&download=false").json()
        self.assertIn("simulated upstream 502 error", diag["content"])
        self.assertIn("***REDACTED***", diag["content"])
        self.assertNotIn("SuperSecretPassword123!", diag["content"])

        dl = self.client.get(f"/api/logs/export?task_id={tid}&download=true")
        self.assertEqual(dl.status_code, 200)
        self.assertIn("attachment;", dl.headers["content-disposition"])

        cleared = self.client.delete(f"/api/logs?task_id={tid}").json()
        self.assertGreaterEqual(cleared["deleted"], 1)
        self.assertEqual(self.client.get(f"/api/logs?task_id={tid}").json()["items"], [])

    def test_proxy_circuit_breaker_skips_cooled_nodes_and_resets(self):
        self.client.put(
            "/api/settings",
            json={
                "values": {
                    "dynamic_proxies": "http://bad-node.local:8001\nhttp://good-node.local:8002",
                    "proxy_cooldown_threshold": 2,
                    "proxy_cooldown_seconds": 120,
                }
            },
        )
        self.assertFalse(self.runtime.proxies.record_failure("http://bad-node.local:8001", "tls err 1"))
        self.assertTrue(self.runtime.proxies.record_failure("http://bad-node.local:8001", "tls err 2"))

        picks = [self.runtime.proxies.next_dynamic("dynamic_proxies") for _ in range(4)]
        self.assertEqual(picks, ["http://good-node.local:8002"] * 4)

        status = self.runtime.proxies.pool_health_status("dynamic_proxies")
        self.assertEqual(status["total"], 2)
        self.assertEqual(status["cooling_down"], 1)
        self.assertEqual(status["healthy"], 1)

        reset_count = self.runtime.proxies.reset_cooldowns()
        self.assertEqual(reset_count, 1)
        status_after = self.runtime.proxies.pool_health_status("dynamic_proxies")
        self.assertEqual(status_after["cooling_down"], 0)

    def test_pipeline_runs_steps_sequentially_and_aborts_on_failure(self):
        self.client.post("/api/accounts/import", json={"text": "ok@icloud.com\nbad@icloud.com\n"})
        order: list[tuple[str, str]] = []

        def fake_login(acct, _sess, _cfg, _stop, _log):
            order.append((acct.email, "login"))
            if acct.email == "bad@icloud.com":
                raise RuntimeError("login failed")
            return {"message": "login ok"}

        def fake_mfa(acct, _sess, _cfg, _stop, _log):
            order.append((acct.email, "mfa"))
            return {"message": "mfa ok"}

        self.runtime.engine.register_handler("protocol_login", fake_login)
        self.runtime.engine.register_handler("protocol_mfa", fake_mfa)

        t = self.client.post(
            "/api/tasks/pipeline",
            json={
                "emails": ["ok@icloud.com", "bad@icloud.com"],
                "config": {"steps": ["protocol_login", "protocol_mfa"], "concurrency": 1},
            },
        ).json()
        self.assertTrue(self.runtime.engine.wait_for_task_completion(t["task_id"], timeout=5.0))
        det = self.client.get(f"/api/tasks/{t['task_id']}").json()
        self.assertEqual(det["succeeded"], 1)
        self.assertEqual(det["failed"], 1)
        self.assertEqual(
            order,
            [("ok@icloud.com", "login"), ("ok@icloud.com", "mfa"), ("bad@icloud.com", "login")],
        )

    def test_batch_codex_zip_export(self):
        import io
        import zipfile
        from unittest.mock import patch

        self.client.post("/api/accounts/import", json={"text": "fresh1@icloud.com\nfresh2@icloud.com\n"})

        # Give fresh1 a token, leave fresh2 without a token -> zip should include fresh1 + summary listing fresh2 skipped
        self.runtime.accounts.upsert_session("fresh1@icloud.com", {"access_token": "eyJhbGciOiJub25lIn0.e30.sig"})
        fake_auth = {
            "auth_mode": "agent_identity",
            "agent_identity": {
                "agent_runtime_id": "rt_zip_1",
                "agent_private_key": "k",
                "account_id": "a",
                "chatgpt_user_id": "u",
                "email": "fresh1@icloud.com",
                "plan_type": "free",
                "chatgpt_account_is_fedramp": False,
            },
        }
        with patch("adapters.codex_agent.create_codex_agent_identity", return_value=fake_auth):
            r_zip = self.client.post(
                "/api/accounts/export-codex-zip",
                json={
                    "emails": ["fresh1@icloud.com", "fresh2@icloud.com"],
                    "mode": "agent_identity",
                    "verify_task": False,
                },
            )
            self.assertEqual(r_zip.status_code, 200)
            self.assertEqual(r_zip.headers["x-codex-succeeded"], "1")
            self.assertEqual(r_zip.headers["x-codex-failed"], "1")
            with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
                names = zf.namelist()
                self.assertIn("_summary.txt", names)
                self.assertTrue(any("fresh1_icloud.com_auth.json" in n for n in names))
                self.assertIn("fresh2@icloud.com", zf.read("_summary.txt").decode("utf-8"))

    def test_register_task_passes_headless_low_traffic_and_hero_sms_provider(self):
        from unittest.mock import patch
        from adapters.hero_sms import HeroSmsPhoneProvider

        self.client.post("/api/accounts/import", json={"text": "reg@icloud.com\n"})
        self.client.put(
            "/api/settings",
            json={
                "values": {
                    "headless": True,
                    "low_traffic_api": True,
                    "auto_register_mfa": True,
                    "hero_sms_api_key": "fake_hero_key",
                    "hero_sms_max_price": "0.35",
                    "hero_sms_auto_lowest_price": True,
                }
            },
        )
        captured: dict = {}

        def fake_register(account, **kwargs):
            captured["email"] = account.email
            captured.update(kwargs)
            return {"access_token": "", "storage_state_json": '{"cookies":[]}'}

        with patch("workbench.jobs.engine.run_browser_registration", side_effect=fake_register):
            t = self.client.post("/api/tasks/register", json={"emails": ["reg@icloud.com"]}).json()
            self.assertTrue(self.runtime.engine.wait_for_task_completion(t["task_id"], timeout=5.0))

        self.assertTrue(captured["headless"])
        self.assertTrue(captured["low_traffic_api"])
        self.assertTrue(captured["auto_register_mfa"])
        self.assertIsInstance(captured["phone_provider"], HeroSmsPhoneProvider)
        self.assertEqual(captured["phone_provider"].config.api_key, "fake_hero_key")
        self.assertAlmostEqual(captured["phone_provider"].config.max_price, 0.35)

    def test_register_worker_falls_back_to_system_chrome_when_bundled_chromium_missing(self):
        from unittest.mock import MagicMock
        from core.app_models import MailAccount
        from adapters.proxy_core import ProxyConfig
        from engines.register_worker import OpenAIRegisterPayLinkWorker

        logs: list[str] = []
        worker = OpenAIRegisterPayLinkWorker(
            MailAccount("h@icloud.com", "", "", "", ""),
            "无卡长链接 DE/EUR",
            True,
            ProxyConfig(),
            ProxyConfig(),
            logs.append,
        )
        fake_ctx = MagicMock()
        fake_browser = MagicMock()
        fake_browser.new_context.return_value = fake_ctx

        calls: list[dict] = []

        def fake_launch(**kwargs):
            calls.append(kwargs)
            if "channel" not in kwargs:
                raise RuntimeError("BrowserType.launch: Executable doesn't exist at /missing/chrome.exe")
            return fake_browser

        fake_p = MagicMock()
        fake_p.chromium.launch.side_effect = fake_launch
        browser, ctx = worker._new_browser_context(fake_p, ProxyConfig())
        self.assertIs(browser, fake_browser)
        self.assertIs(ctx, fake_ctx)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0]["headless"])
        self.assertEqual(calls[1]["channel"], "chrome")
        self.assertTrue(any("已自动切换使用本机 chrome" in m for m in logs))

    def test_register_auto_moves_pending_group_and_skips_already_registered(self):
        from unittest.mock import patch

        self.client.post(
            "/api/accounts/import",
            json={
                "default_group": "iCloud待注册",
                "text": (
                    "fresh_pending@icloud.com----http://127.0.0.1:8665/api/messages?q=fresh_pending%40icloud.com\n"
                    "already_done@icloud.com----http://127.0.0.1:8665/api/messages?q=already_done%40icloud.com\n"
                ),
            },
        )
        # Ensure both start in iCloud待注册, and mark already_done as already having a session & 2FA
        self.runtime.accounts.set_group_bulk(["fresh_pending@icloud.com", "already_done@icloud.com"], "iCloud待注册")
        self.runtime.accounts.update_account_fields(
            "already_done@icloud.com",
            openai_mfa_enabled=True,
            openai_totp_secret="JBSWY3DPEHPK3PXP",
        )
        self.runtime.accounts.upsert_session("already_done@icloud.com", {"access_token": "existing-at"})

        registered_emails: list[str] = []

        def fake_register(account, **_kwargs):
            registered_emails.append(account.email)
            return {
                "access_token": "new-at",
                "session_json": '{"accessToken":"new-at"}',
                "mfa_enabled": True,
            }

        with patch("workbench.jobs.engine.run_browser_registration", side_effect=fake_register):
            t = self.client.post(
                "/api/tasks/register",
                json={"emails": ["fresh_pending@icloud.com", "already_done@icloud.com"], "config": {"concurrency": 1}},
            ).json()
            self.assertTrue(self.runtime.engine.wait_for_task_completion(t["task_id"], timeout=5.0))

        # Only fresh_pending should actually run browser registration; already_done must be skipped
        self.assertEqual(registered_emails, ["fresh_pending@icloud.com"])
        self.assertEqual(self.client.get("/api/accounts/fresh_pending@icloud.com").json()["group"], "iCloud")
        self.assertEqual(self.client.get("/api/accounts/already_done@icloud.com").json()["group"], "iCloud")

    def test_promo_and_liveness_detect_team_workspace_and_api_filters_by_account_type(self):
        from unittest.mock import patch

        self.client.post(
            "/api/accounts/import",
            json={
                "default_group": "iCloud",
                "text": (
                    "team_a@icloud.com\n"
                    "team_b@icloud.com\n"
                    "free_c@icloud.com\n"
                ),
            },
        )
        for em in ("team_a@icloud.com", "team_b@icloud.com", "free_c@icloud.com"):
            self.runtime.accounts.upsert_session(em, {"access_token": f"at-{em}"})

        def fake_promo(account, *_a, **_kw):
            is_team = account.email == "team_a@icloud.com"
            return {
                "me": {"status": "available"},
                "promos": {},
                "v4": {"status": "ok"},
                "promo_status": "not_eligible",
                "promo_eligible": False,
                "eligible_coupons": [],
                "team_status": "not_eligible",
                "plus_status": "not_eligible",
                "v4_campaigns": [],
                "v4_plan_types": ["free", "team"] if is_team else ["free"],
                "v4_workspaces": [{"account_id": "ws1", "plan_type": "team", "name": "Alpha Team", "active": True}] if is_team else [],
                "team_workspaces": [{"account_id": "ws1", "plan_type": "team", "name": "Alpha Team", "active": True}] if is_team else [],
                "has_team_workspace": is_team,
                "detected_account_type": "team" if is_team else "free",
                "refreshed_session": {},
            }

        def fake_liveness(account, *_a, **_kw):
            return {
                "liveness": {"status": "alive"},
                "status": "alive",
                "refreshed_session": {},
                "v4_plan_types": ["free", "team"],
                "v4_workspaces": [{"account_id": "ws2", "plan_type": "team", "name": "Beta Team", "active": True}],
                "team_workspaces": [{"account_id": "ws2", "plan_type": "team", "name": "Beta Team", "active": True}],
                "has_team_workspace": True,
                "detected_account_type": "team",
            }

        with patch("workbench.jobs.engine.check_promo_for_account", side_effect=fake_promo):
            t1 = self.client.post(
                "/api/tasks/promo_check",
                json={"emails": ["team_a@icloud.com", "free_c@icloud.com"], "config": {"concurrency": 1}},
            ).json()
            self.assertTrue(self.runtime.engine.wait_for_task_completion(t1["task_id"], timeout=5.0))

        with patch("workbench.jobs.engine.check_liveness_for_account", side_effect=fake_liveness):
            t2 = self.client.post(
                "/api/tasks/liveness",
                json={"emails": ["team_b@icloud.com"], "config": {"concurrency": 1}},
            ).json()
            self.assertTrue(self.runtime.engine.wait_for_task_completion(t2["task_id"], timeout=5.0))

        q_team = self.client.get("/api/accounts?account_type=team").json()
        self.assertEqual(sorted(x["email"] for x in q_team["items"]), ["team_a@icloud.com", "team_b@icloud.com"])
        self.assertEqual(q_team["stats"]["team_accounts"], 2)
        self.assertTrue(all(x["has_team_workspace"] for x in q_team["items"]))
        self.assertEqual(q_team["items"][0]["team_workspaces"][0]["plan_type"], "team")

        q_free = self.client.get("/api/accounts?account_type=free").json()
        self.assertEqual([x["email"] for x in q_free["items"]], ["free_c@icloud.com"])

        q_emails = self.client.get("/api/accounts/emails?account_type=paid").json()
        self.assertEqual(sorted(q_emails["emails"]), ["team_a@icloud.com", "team_b@icloud.com"])

    def test_deactivated_accounts_are_auto_deleted_while_normal_failures_are_kept(self):
        from unittest.mock import patch

        self.client.post(
            "/api/accounts/import",
            json={
                "group": "iCloud",
                "text": (
                    "banned_promo@icloud.com\n"
                    "banned_live@icloud.com\n"
                    "keep_fail@icloud.com\n"
                ),
            },
        )
        for em in ("banned_promo@icloud.com", "banned_live@icloud.com", "keep_fail@icloud.com"):
            self.runtime.accounts.upsert_session(em, {"access_token": f"at-{em}"})

        def fake_promo(account, *_a, **_kw):
            if account.email == "banned_promo@icloud.com":
                raise RuntimeError("账号已被 OpenAI 停用 (account_deactivated)")
            raise RuntimeError("邮箱验证码被拒绝（HTTP 401，wrong_email_otp_code）")

        def fake_liveness(account, *_a, **_kw):
            return {
                "liveness": {"status": "deactivated", "reason": "account_deactivated"},
                "status": "deactivated",
                "refreshed_session": {},
            }

        with patch("workbench.jobs.engine.check_promo_for_account", side_effect=fake_promo):
            t1 = self.client.post(
                "/api/tasks/promo_check",
                json={"emails": ["banned_promo@icloud.com", "keep_fail@icloud.com"], "config": {"concurrency": 1}},
            ).json()
            self.assertTrue(self.runtime.engine.wait_for_task_completion(t1["task_id"], timeout=5.0))

        with patch("workbench.jobs.engine.check_liveness_for_account", side_effect=fake_liveness):
            t2 = self.client.post(
                "/api/tasks/liveness",
                json={"emails": ["banned_live@icloud.com"], "config": {"concurrency": 1}},
            ).json()
            self.assertTrue(self.runtime.engine.wait_for_task_completion(t2["task_id"], timeout=5.0))

        self.assertIsNone(self.runtime.accounts.get_account("banned_promo@icloud.com"))
        self.assertIsNone(self.runtime.accounts.get_session("banned_promo@icloud.com"))
        self.assertIsNone(self.runtime.accounts.get_account("banned_live@icloud.com"))
        self.assertIsNone(self.runtime.accounts.get_session("banned_live@icloud.com"))
        self.assertIsNotNone(self.runtime.accounts.get_account("keep_fail@icloud.com"))
        self.assertIsNotNone(self.runtime.accounts.get_session("keep_fail@icloud.com"))

        d1 = self.runtime.tasks.get_task_detail(t1["task_id"])
        by_email = {item["email"]: item for item in (d1 or {}).get("items", [])}
        self.assertIn("已自动删除", by_email["banned_promo@icloud.com"]["message"])
        self.assertNotIn("已自动删除", by_email["keep_fail@icloud.com"]["message"])

    def test_hero_sms_status_and_default_country_setting(self):
        from unittest.mock import patch
        from adapters.hero_sms import PriceQuote

        # Without API key configured -> 400
        r_empty = self.client.post("/api/settings/hero-sms/status", json={})
        self.assertEqual(r_empty.status_code, 400)
        self.assertIn("API Key", r_empty.json()["detail"])

        # Save settings including hero_sms_default_country
        r_save = self.client.put(
            "/api/settings",
            json={
                "values": {
                    "hero_sms_api_key": "secret-hero-token-123",
                    "hero_sms_default_country": 4,
                    "hero_sms_max_price": 0.04,
                }
            },
        )
        self.assertEqual(r_save.status_code, 200)
        self.assertEqual(r_save.json()["values"]["hero_sms_default_country"], 4)

        with (
            patch("workbench.api.routes_settings.HeroSmsClient.get_balance", return_value=15.6319),
            patch(
                "workbench.api.routes_settings.HeroSmsClient.get_countries",
                return_value={
                    4: {"id": 4, "name": "菲律宾", "chn": "菲律宾", "eng": "Philippines", "rus": "", "visible": True},
                    73: {"id": 73, "name": "巴西", "chn": "巴西", "eng": "Brazil", "rus": "", "visible": True},
                },
            ),
            patch(
                "workbench.api.routes_settings.HeroSmsClient.get_price_quotes",
                return_value=[
                    PriceQuote(service="dr", country=4, price=0.025, count=12000),
                    PriceQuote(service="dr", country=73, price=0.045, count=80000),
                ],
            ),
        ):
            r_ok = self.client.post("/api/settings/hero-sms/status", json={})

        self.assertEqual(r_ok.status_code, 200)
        payload = r_ok.json()
        self.assertTrue(payload["ok"])
        self.assertAlmostEqual(payload["balance"], 15.6319, places=4)
        self.assertEqual(payload["default_country"], 4)
        self.assertEqual(payload["in_stock_countries"], 2)
        self.assertEqual([c["id"] for c in payload["countries"]], [4, 73])
        self.assertTrue(payload["countries"][0]["within_cap"])
        self.assertFalse(payload["countries"][1]["within_cap"])

        # Error masks raw api_key
        with patch(
            "workbench.api.routes_settings.HeroSmsClient.get_balance",
            side_effect=RuntimeError("BAD_KEY secret-hero-token-123"),
        ):
            r_bad = self.client.post("/api/settings/hero-sms/status", json={})
        self.assertEqual(r_bad.status_code, 400)
        self.assertNotIn("secret-hero-token-123", r_bad.json()["detail"])

    def test_phone_filter_and_promo_sync_phone_number(self):
        from unittest.mock import patch

        r_imp = self.client.post(
            "/api/accounts/import",
            json={
                "text": "with_phone@icloud.com\nno_phone@icloud.com",
                "default_group": "iCloud",
            },
        )
        self.assertEqual(r_imp.status_code, 200)
        self.assertEqual(r_imp.json()["imported_accounts"], 2)
        self.runtime.accounts.upsert_session("with_phone@icloud.com", {"access_token": "tok-1"})
        self.runtime.accounts.upsert_session("no_phone@icloud.com", {"access_token": "tok-2"})

        def fake_promo(account, session_payload, **kwargs):
            pn = "+66889942756" if account.email == "with_phone@icloud.com" else ""
            return {
                "me": {"status": "available", "phone_number": pn},
                "promos": {},
                "v4": {"status": "ok", "campaigns": [], "plan_types": ["plus"]},
                "promo_status": "not_eligible",
                "promo_eligible": False,
                "eligible_coupons": [],
                "team_status": "not_eligible",
                "plus_status": "skipped",
                "v4_campaigns": [],
                "v4_plan_types": ["plus"],
                "v4_workspaces": [],
                "team_workspaces": [],
                "has_team_workspace": False,
                "detected_account_type": "plus",
                "phone_number": pn,
                "refreshed_session": {},
            }

        with patch("workbench.jobs.engine.check_promo_for_account", side_effect=fake_promo):
            r_task = self.client.post(
                "/api/tasks/promo_check",
                json={"emails": ["with_phone@icloud.com", "no_phone@icloud.com"], "config": {"concurrency": 2}},
            )
            self.assertEqual(r_task.status_code, 200)
            tid = r_task.json()["task_id"]
            self.assertTrue(self.runtime.engine.wait_for_task_completion(tid, timeout=5.0))
            detail = self.runtime.tasks.get_task_detail(tid)
            self.assertEqual((detail or {}).get("failed"), 0, detail)

        r_has = self.client.get("/api/accounts", params={"phone": "has_phone"})
        self.assertEqual(r_has.status_code, 200)
        has_data = r_has.json()
        self.assertEqual(has_data["total"], 1)
        self.assertEqual(has_data["items"][0]["email"], "with_phone@icloud.com")
        self.assertEqual(has_data["items"][0]["auth_phone_number"], "+66889942756")
        self.assertEqual(has_data["stats"]["with_phone"], 1)

        r_no = self.client.get("/api/accounts/emails", params={"phone": "no_phone"})
        self.assertEqual(r_no.status_code, 200)
        self.assertEqual(r_no.json()["emails"], ["no_phone@icloud.com"])

    def test_db_maintenance_sanitizes_results_cleans_orphans_and_tags_mfa_error(self):
        from unittest.mock import patch

        self.client.post("/api/accounts/import", json={"text": "alive@icloud.com\nmfa_bad@icloud.com\n"})
        self.runtime.accounts.upsert_session("alive@icloud.com", {"access_token": "tok-alive"})
        self.runtime.accounts.upsert_session("orphan_ghost@icloud.com", {"access_token": "tok-orphan"})

        # Task item result should strip sensitive fields on write
        tid = self.runtime.tasks.create_task("phone_verify", ["alive@icloud.com"])
        self.runtime.tasks.update_task_item(
            tid,
            "alive@icloud.com",
            status="ok",
            result={
                "phone_number": "+5511999999999",
                "storage_state_json": '{"cookies":[{"name":"secret"}]}',
                "access_token": "should_not_persist",
                "refreshed_session": {"access_token": "secret2"},
            },
        )
        saved_item = self.runtime.tasks.get_task_detail(tid)["items"][0]["result"]
        self.assertEqual(saved_item["phone_number"], "+5511999999999")
        self.assertNotIn("storage_state_json", saved_item)
        self.assertNotIn("access_token", saved_item)
        self.assertNotIn("refreshed_session", saved_item)

        # Run maintenance endpoint -> cleans orphan_ghost session
        r_maint = self.client.post(
            "/api/backups/maintenance",
            json={"clean_orphans": True, "max_event_logs": 100, "vacuum": True, "create_safety_backup": True},
        )
        self.assertEqual(r_maint.status_code, 200)
        m = r_maint.json()
        self.assertTrue(m["ok"])
        self.assertEqual(m["orphan_sessions_deleted"], 1)
        self.assertTrue(m["safety_backup"])
        self.assertEqual(m["status"]["orphan_sessions_count"], 0)

        # 2FA incorrect_code auto-tags status as 2FA异常
        with patch(
            "workbench.jobs.engine.check_promo_for_account",
            side_effect=RuntimeError("2FA 验证码被拒绝（HTTP 403，incorrect_code）"),
        ):
            t_mfa = self.client.post(
                "/api/tasks/promo_check",
                json={"emails": ["mfa_bad@icloud.com"], "config": {"concurrency": 1}},
            ).json()
            self.assertTrue(self.runtime.engine.wait_for_task_completion(t_mfa["task_id"], timeout=5.0))
        bad_acct = self.runtime.accounts.get_account("mfa_bad@icloud.com")
        self.assertEqual(bad_acct.status, "2FA异常")

        # RT keeper status & run-now endpoints respond cleanly
        r_rk = self.client.get("/api/settings/rt-keeper/status")
        self.assertEqual(r_rk.status_code, 200)
        self.assertFalse(r_rk.json()["enabled"])
        r_now = self.client.post("/api/settings/rt-keeper/run-now")
        self.assertEqual(r_now.status_code, 200)
        self.assertTrue(r_now.json()["ok"])
        self.assertFalse(r_now.json()["triggered"])

    def test_account_notes_persistence_batch_notes_and_passwordless_totp(self):
        self.client.post("/api/accounts/import", json={"text": "n1@icloud.com\nn2@icloud.com\n"})

        # Single PATCH notes + TOTP secret
        r_p = self.client.patch(
            "/api/accounts/n1@icloud.com",
            json={"notes": "巴西接码Plus", "openai_totp_secret": "JBSWY3DPEHPK3PXP"},
        )
        self.assertEqual(r_p.status_code, 200)
        self.assertEqual(r_p.json()["notes"], "巴西接码Plus")

        # Search by notes works
        r_q = self.client.get("/api/accounts", params={"search": "巴西接码"})
        self.assertEqual(r_q.status_code, 200)
        self.assertEqual([x["email"] for x in r_q.json()["items"]], ["n1@icloud.com"])

        # Re-importing the same account with empty notes preserves existing notes
        self.client.post("/api/accounts/import", json={"text": "n1@icloud.com\n"})
        self.assertEqual(self.runtime.accounts.get_account("n1@icloud.com").notes, "巴西接码Plus")

        # Batch notes sets notes for multiple accounts
        r_bn = self.client.post(
            "/api/accounts/batch-notes",
            json={"emails": ["n1@icloud.com", "n2@icloud.com"], "notes": "已上中转", "append": True},
        )
        self.assertEqual(r_bn.status_code, 200)
        self.assertEqual(r_bn.json()["updated"], 2)
        self.assertEqual(self.runtime.accounts.get_account("n1@icloud.com").notes, "巴西接码Plus | 已上中转")
        self.assertEqual(self.runtime.accounts.get_account("n2@icloud.com").notes, "已上中转")

        # Live TOTP endpoint returns 6-digit code without exposing secret
        r_totp = self.client.get("/api/accounts/n1@icloud.com/totp")
        self.assertEqual(r_totp.status_code, 200)
        td = r_totp.json()
        self.assertEqual(len(td["code"]), 6)
        self.assertTrue(td["code"].isdigit())
        self.assertNotIn("secret", td)
        self.assertEqual(self.client.get("/api/accounts/n2@icloud.com/totp").status_code, 400)


if __name__ == "__main__":
    unittest.main()
