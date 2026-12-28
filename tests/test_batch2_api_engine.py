"""Comprehensive tests for Batch 2B: security boundary, zero-thread SSE, TaskEngine, routes, and RT Keeper."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from core.app_models import MailAccount
from adapters.hero_sms import HeroSmsLowBalanceError, PriceQuote
from adapters.proxy_core import ProxyConfig
from core.task_control import TaskCancelledError
from workbench.api import WorkbenchRuntime, create_app
from workbench.jobs import EventBus, RtAutoRefreshKeeper, TaskEngine
from workbench.jobs.catalog import is_retryable_proxy_error
from workbench.protocol import DeviceAuthNeedsBrowserError, RtAuthNeedsBrowserError
from workbench.protocol.rt_auth import RtRefreshError


def _fake_jwt(exp: int) -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(
        json.dumps({"exp": exp, "https://api.openai.com/auth": {"chatgpt_plan_type": "free"}}).encode()
    ).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class SecurityAndSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.rt = WorkbenchRuntime(
            db_path=self.root / "sec_test.db",
            auto_migrate_legacy=False,
            auto_backup=False,
        )
        self.app = create_app(self.rt, web_dist_dir=self.root / "no_dist")
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.rt.close()
        self._tmp.cleanup()

    def test_cors_and_cross_site_security_boundary(self):
        # Malicious cross-origin Origin rejected with 403
        for bad_origin in ("https://evil.example", "http://localhost.evil.com", "null", "http://127.0.0.1.evil.test"):
            r = self.client.get("/api/accounts", headers={"Origin": bad_origin})
            self.assertEqual(r.status_code, 403, f"Expected 403 for Origin={bad_origin}")

        # Sec-Fetch-Site: cross-site rejected with 403 even without Origin
        r_sfs = self.client.get("/api/accounts", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r_sfs.status_code, 403)

        # Valid localhost / 127.0.0.1 origins allowed and echoed with credentials=true
        for good_origin in ("http://localhost:5173", "http://127.0.0.1:8765", "https://localhost:8443"):
            r = self.client.get("/api/health", headers={"Origin": good_origin, "Sec-Fetch-Site": "same-site"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers.get("access-control-allow-origin"), good_origin)
            self.assertEqual(r.headers.get("access-control-allow-credentials"), "true")

        # Valid localhost CORS preflight succeeds
        r_opt = self.client.options(
            "/api/settings",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type,x-workbench-token",
            },
        )
        self.assertEqual(r_opt.status_code, 200)
        self.assertEqual(r_opt.headers.get("access-control-allow-origin"), "http://localhost:5173")

        # Disallowed origin preflight has no ACAO header
        r_bad_opt = self.client.options(
            "/api/settings",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "PUT",
            },
        )
        self.assertIn(r_bad_opt.status_code, (400, 403))
        self.assertIsNone(r_bad_opt.headers.get("access-control-allow-origin"))

    def test_optional_workbench_api_token_auth(self):
        with patch.dict(os.environ, {"WORKBENCH_API_TOKEN": "top-secret-local-token"}):
            # Missing or wrong token -> 401
            self.assertEqual(self.client.get("/api/health").status_code, 401)
            self.assertEqual(
                self.client.get("/api/health", headers={"X-Workbench-Token": "wrong"}).status_code,
                401,
            )
            # Valid header -> 200
            self.assertEqual(
                self.client.get("/api/health", headers={"X-Workbench-Token": "top-secret-local-token"}).status_code,
                200,
            )
            # Valid query param (SSE compatibility) -> 200
            self.assertEqual(
                self.client.get("/api/health?token=top-secret-local-token").status_code,
                200,
            )
            # Valid same-origin cookie -> 200
            self.assertEqual(
                self.client.get("/api/health", headers={"Cookie": "workbench_token=top-secret-local-token"}).status_code,
                200,
            )
            # OPTIONS preflight from localhost still succeeds without token
            r_opt = self.client.options(
                "/api/health",
                headers={"Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "GET"},
            )
            self.assertEqual(r_opt.status_code, 200)

    def test_settings_masks_secrets_and_preserves_on_masked_put(self):
        # Initially unset
        r0 = self.client.get("/api/settings").json()["values"]
        self.assertEqual(r0["hero_sms_api_key"], "")
        self.assertFalse(r0["hero_sms_api_key_set"])

        # Save real secrets
        r1 = self.client.put(
            "/api/settings",
            json={
                "values": {
                    "hero_sms_api_key": "hero-live-key-9876",
                    "local_proxy": "http://127.0.0.1:7890",
                }
            },
        )
        self.assertEqual(r1.status_code, 200)
        vals1 = r1.json()["values"]
        self.assertEqual(vals1["hero_sms_api_key"], "••••9876")
        self.assertTrue(vals1["hero_sms_api_key_set"])

        # Echoing masked placeholder back in PUT preserves real secret in SQLite
        r2 = self.client.put(
            "/api/settings",
            json={
                "values": {
                    "hero_sms_api_key": "••••9876",
                    "hero_sms_api_key_set": True,
                    "local_proxy": "http://127.0.0.1:7891",
                }
            },
        )
        self.assertEqual(r2.status_code, 200)
        raw_db = self.rt.settings.get_all()
        self.assertEqual(raw_db["hero_sms_api_key"], "hero-live-key-9876")
        self.assertEqual(raw_db["local_proxy"], "http://127.0.0.1:7891")
        self.assertNotIn("hero_sms_api_key_set", raw_db)

        # Explicit empty string clears secret
        r3 = self.client.put("/api/settings", json={"values": {"hero_sms_api_key": ""}})
        self.assertEqual(r3.status_code, 200)
        self.assertFalse(r3.json()["values"]["hero_sms_api_key_set"])
        self.assertEqual(self.rt.settings.get_all().get("hero_sms_api_key"), "")

    def test_hero_sms_status_ssrf_defense_and_serial_caching(self):
        self.client.put("/api/settings", json={"values": {"hero_sms_api_key": "saved-real-hero-key-5555"}})

        # Non-HTTPS URL rejected
        r_http = self.client.post(
            "/api/settings/hero-sms/status",
            json={"base_url": "http://hero-sms.com/stubs/handler_api.php"},
        )
        self.assertEqual(r_http.status_code, 400)

        # Private/loopback IP rejected even with explicit API key
        for bad_url in (
            "https://127.0.0.1/stubs/handler_api.php",
            "https://169.254.169.254/latest/meta-data",
            "https://localhost/stubs",
        ):
            r_priv = self.client.post(
                "/api/settings/hero-sms/status",
                json={"base_url": bad_url, "api_key": "explicit-key"},
            )
            self.assertEqual(r_priv.status_code, 400, f"Expected 400 for {bad_url}")

        # Non-whitelisted HTTPS host CANNOT carry saved API key (empty or masked placeholder)
        with patch("workbench.api.routes_settings.HeroSmsClient.get_balance") as mock_bal:
            r_ssrf1 = self.client.post(
                "/api/settings/hero-sms/status",
                json={"base_url": "https://attacker.example/collect"},
            )
            r_ssrf2 = self.client.post(
                "/api/settings/hero-sms/status",
                json={"base_url": "https://attacker.example/collect", "api_key": "••••5555"},
            )
            self.assertEqual(r_ssrf1.status_code, 400)
            self.assertEqual(r_ssrf2.status_code, 400)
            mock_bal.assert_not_called()

        # Non-whitelisted public HTTPS host IS allowed when explicit raw API key is provided
        with (
            patch("workbench.api.routes_settings.HeroSmsClient.get_balance", return_value=5.0) as m_bal,
            patch("workbench.api.routes_settings.HeroSmsClient.get_countries", return_value={4: {"chn": "菲律宾", "eng": "Philippines"}}),
            patch("workbench.api.routes_settings.HeroSmsClient.get_price_quotes", return_value=[PriceQuote("dr", 4, 0.1, 10)]),
        ):
            r_explicit = self.client.post(
                "/api/settings/hero-sms/status",
                json={"base_url": "https://custom-sms-provider.example/stubs", "api_key": "caller-owned-key"},
            )
            self.assertEqual(r_explicit.status_code, 200)
            m_bal.assert_called_once()

        # Whitelisted subdomain works with masked placeholder and caches countries/quotes across rapid calls
        with (
            patch("workbench.api.routes_settings.HeroSmsClient.get_balance", return_value=9.5) as m_bal2,
            patch(
                "workbench.api.routes_settings.HeroSmsClient.get_countries",
                return_value={4: {"chn": "菲律宾", "eng": "Philippines"}},
            ) as m_ctry,
            patch(
                "workbench.api.routes_settings.HeroSmsClient.get_price_quotes",
                return_value=[PriceQuote("dr", 4, 0.05, 100)],
            ) as m_quotes,
        ):
            r_w1 = self.client.post(
                "/api/settings/hero-sms/status",
                json={"base_url": "https://api.hero-sms.com/stubs/handler_api.php", "api_key": "••••5555"},
            )
            r_w2 = self.client.post(
                "/api/settings/hero-sms/status",
                json={"base_url": "https://api.hero-sms.com/stubs/handler_api.php"},
            )
            self.assertEqual(r_w1.status_code, 200)
            self.assertEqual(r_w2.status_code, 200)
            self.assertEqual(m_bal2.call_count, 2)
            self.assertEqual(m_ctry.call_count, 1)
            self.assertEqual(m_quotes.call_count, 1)


class AsyncEventBusAndSseTests(unittest.TestCase):
    def test_event_bus_subscribe_async_cross_thread_and_drop_oldest(self):
        bus = EventBus()

        async def _scenario():
            q, unsub = bus.subscribe_async(maxsize=2)
            try:
                def _publisher():
                    bus.publish("log", {"message": "m1"})
                    bus.publish("log", {"message": "m2"})
                    bus.publish("log", {"message": "m3"})

                t = threading.Thread(target=_publisher)
                t.start()
                t.join(timeout=2.0)
                await asyncio.sleep(0.05)

                got = []
                while not q.empty():
                    got.append(q.get_nowait()["data"]["message"])
                # maxsize=2 drops oldest ("m1") and keeps newest ("m2", "m3")
                self.assertEqual(got, ["m2", "m3"])
            finally:
                unsub()

            # After unsubscribe, publishing does not enqueue
            bus.publish("log", {"message": "m4"})
            await asyncio.sleep(0.02)
            self.assertTrue(q.empty())

        asyncio.run(_scenario())

    def test_sse_stream_endpoint_uses_async_queue_without_to_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = WorkbenchRuntime(db_path=Path(tmp) / "sse.db", auto_migrate_legacy=False, auto_backup=False)
            app = create_app(rt, web_dist_dir=Path(tmp) / "no_dist")
            try:
                with patch("asyncio.to_thread", side_effect=AssertionError("SSE must not call asyncio.to_thread")):
                    async def _consume():
                        from workbench.api.routes_events import event_stream

                        disconnected = {"flag": False}

                        class _FakeRequest:
                            def __init__(self, app_obj):
                                self.app = app_obj

                            async def is_disconnected(self) -> bool:
                                return disconnected["flag"]

                        resp = await event_stream(_FakeRequest(app))
                        gen = resp.body_iterator
                        first = await gen.__anext__()
                        self.assertIn("event: hello", first)

                        # Publish from a separate thread
                        t = threading.Thread(target=lambda: rt.bus.publish("task_updated", {"task_id": "t1", "done_count": 1}))
                        t.start()
                        t.join(timeout=2.0)

                        second = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
                        self.assertIn("event: task_updated", second)
                        self.assertIn('"done_count": 1', second)
                        disconnected["flag"] = True
                        await gen.aclose()

                    asyncio.run(_consume())
            finally:
                rt.close()


class TaskEngineAndCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.rt = WorkbenchRuntime(
            db_path=self.root / "eng_test.db",
            auto_migrate_legacy=False,
            auto_backup=False,
        )

    def tearDown(self) -> None:
        self.rt.close()
        self._tmp.cleanup()

    def test_catalog_is_retryable_proxy_error_excludes_rt_browser_and_herosms(self):
        self.assertFalse(is_retryable_proxy_error(RtAuthNeedsBrowserError("Cloudflare 403 Just a moment")))
        self.assertFalse(is_retryable_proxy_error(DeviceAuthNeedsBrowserError("sentinel 403")))
        self.assertFalse(is_retryable_proxy_error(HeroSmsLowBalanceError("429 Too Many Requests")))

        class HeroSmsRateLimitError(RuntimeError):
            pass

        self.assertFalse(is_retryable_proxy_error(HeroSmsRateLimitError("429 Too Many Requests")))
        self.assertFalse(is_retryable_proxy_error(RuntimeError("HeroSMS API 请求失败: 429 Too Many Requests")))
        self.assertFalse(is_retryable_proxy_error(TimeoutError("HeroSMS request timed out")))
        self.assertTrue(is_retryable_proxy_error(RuntimeError("curl: (35) TLS connect error")))
        self.assertTrue(is_retryable_proxy_error(ConnectionResetError("Connection reset by peer")))

    def test_submit_task_dedupes_case_insensitive_and_emits_lightweight_task_updated(self):
        self.rt.accounts.upsert_account(MailAccount("Dup@iCloud.com", "", "", "", ""))
        self.rt.accounts.upsert_account(MailAccount("other@icloud.com", "", "", "", ""))

        calls: list[str] = []
        self.rt.engine.register_handler("liveness", lambda a, s, c, ev, log: (calls.append(a.email), {"message": "ok"})[1])
        sub_q = self.rt.bus.subscribe()

        try:
            with patch.object(self.rt.engine.tasks, "get_task_detail", wraps=self.rt.engine.tasks.get_task_detail) as spy_detail:
                task = self.rt.engine.submit_task(
                    "liveness",
                    ["Dup@iCloud.com", "dup@icloud.com", " DUP@icloud.com ", "other@icloud.com"],
                    config={"concurrency": 2},
                )
                self.assertEqual(task["total"], 2)
                self.assertTrue(self.rt.engine.wait_for_task_completion(task["task_id"], timeout=5.0))
                # Only submit_task() itself calls get_task_detail once; _run_batch never calls it per item!
                self.assertEqual(spy_detail.call_count, 1)
        finally:
            self.rt.bus.unsubscribe(sub_q)

        self.assertEqual(len(calls), 2)
        events = []
        while not sub_q.empty():
            events.append(sub_q.get_nowait())
        task_updates = [e["data"] for e in events if e["type"] == "task_updated"]
        self.assertGreaterEqual(len(task_updates), 2)
        for upd in task_updates:
            self.assertNotIn("items", upd)
        with_changed = [u for u in task_updates if "changed_item" in u]
        self.assertEqual(len(with_changed), 2)
        self.assertEqual({u["changed_item"]["status"] for u in with_changed}, {"ok"})

    def test_logout_devices_all_clears_session_fields(self):
        self.rt.accounts.upsert_account(MailAccount("lo@icloud.com", "", "", "", ""))
        self.rt.accounts.upsert_session(
            "lo@icloud.com",
            {
                "access_token": _fake_jwt(int(time.time()) + 3600),
                "session_json": '{"accessToken":"tok"}',
                "storage_state_json": '{"cookies":[{"name":"a","value":"b"}]}',
                "paylink_url": "https://pay.example/keep",
            },
        )
        with patch(
            "workbench.jobs.engine.logout_devices_via_protocol",
            return_value={"mode": "all", "relogged_in": False, "message": "已注销全部设备"},
        ):
            t = self.rt.engine.submit_task(
                "logout_devices",
                ["lo@icloud.com"],
                config={"mode": "all", "relogin_after": False, "concurrency": 1},
            )
            self.assertTrue(self.rt.engine.wait_for_task_completion(t["task_id"], timeout=5.0))

        sess = self.rt.accounts.get_session("lo@icloud.com")
        self.assertEqual(sess["access_token"], "")
        self.assertEqual(sess["token_exp"], 0)
        self.assertEqual(sess["session_json"], "")
        self.assertEqual(sess["storage_state_json"], "")
        self.assertEqual(sess["paylink_url"], "https://pay.example/keep")

    def test_device_auth_relogin_updates_current_session_for_enable_setting(self):
        self.rt.accounts.upsert_account(MailAccount("devre@icloud.com", "", "", "", ""))
        # Empty session initially -> triggers protocol relogin in browser mode
        new_jwt = _fake_jwt(int(time.time()) + 3600)
        seen_at: list[str] = []

        with (
            patch(
                "workbench.jobs.engine.login_account_via_protocol",
                return_value={"access_token": new_jwt, "storage_state_json": '{"cookies":[{"name":"s","value":"1"}]}'},
            ),
            patch(
                "workbench.jobs.engine.enable_codex_device_code_setting",
                side_effect=lambda at, ss, **_kw: seen_at.append(at),
            ),
            patch(
                "workbench.jobs.engine.run_browser_device_code_authorization",
                return_value={"status": "authorized", "user_code": "ABCD-EFGH9", "client": "codex"},
            ),
        ):
            t = self.rt.engine.submit_task(
                "device_auth",
                ["devre@icloud.com"],
                config={"user_code": "ABCD-EFGH9", "use_browser": True, "auto_relogin": True, "auto_enable_setting": True},
            )
            self.assertTrue(self.rt.engine.wait_for_task_completion(t["task_id"], timeout=5.0))

        self.assertEqual(seen_at, [new_jwt])

    def test_rt_auth_browser_fallback_releases_protocol_and_respects_browser_limit(self):
        eng = TaskEngine(self.rt.db, self.rt.bus, self.rt.proxies, protocol_limit=2, browser_limit=1)
        self.rt.accounts.upsert_account(MailAccount("r1@icloud.com", "", "", "", ""))
        self.rt.accounts.upsert_account(MailAccount("r2@icloud.com", "", "", "", ""))
        for em in ("r1@icloud.com", "r2@icloud.com"):
            self.rt.accounts.upsert_session(em, {"storage_state_json": '{"cookies":[{"name":"c","value":"1"}]}'})

        active_browsers = 0
        max_concurrent_browsers = 0
        proto_free_during_browser: list[bool] = []
        counter_lock = threading.Lock()

        def fake_browser_rt(account, *_a, **_kw):
            nonlocal active_browsers, max_concurrent_browsers
            with counter_lock:
                active_browsers += 1
                max_concurrent_browsers = max(max_concurrent_browsers, active_browsers)
            # Protocol semaphore must be released before entering browser fallback!
            can_acquire_proto = eng._protocol_sem.acquire(blocking=False)
            if can_acquire_proto:
                eng._protocol_sem.release()
            proto_free_during_browser.append(can_acquire_proto)
            time.sleep(0.15)
            with counter_lock:
                active_browsers -= 1
            return {"refresh_token": f"rt_{account.email}"}

        with (
            patch("workbench.jobs.engine.authorize_rt_via_protocol", side_effect=RtAuthNeedsBrowserError("cf")),
            patch("workbench.jobs.engine.run_browser_rt_authorization", side_effect=fake_browser_rt),
        ):
            t = eng.submit_task("rt_auth", ["r1@icloud.com", "r2@icloud.com"], config={"concurrency": 2})
            self.assertTrue(eng.wait_for_task_completion(t["task_id"], timeout=5.0))

        self.assertEqual(max_concurrent_browsers, 1)
        self.assertEqual(proto_free_during_browser, [True, True])
        detail = self.rt.tasks.get_task_detail(t["task_id"])
        self.assertEqual(detail["succeeded"], 2)

    def test_device_auth_browser_fallback_releases_protocol_and_respects_browser_limit(self):
        eng = TaskEngine(self.rt.db, self.rt.bus, self.rt.proxies, protocol_limit=2, browser_limit=1)
        self.rt.accounts.upsert_account(MailAccount("d1@icloud.com", "", "", "", ""))
        self.rt.accounts.upsert_account(MailAccount("d2@icloud.com", "", "", "", ""))
        for em in ("d1@icloud.com", "d2@icloud.com"):
            self.rt.accounts.upsert_session(em, {"storage_state_json": '{"cookies":[{"name":"c","value":"1"}]}'})

        active_browsers = 0
        max_concurrent_browsers = 0
        proto_free_during_browser: list[bool] = []
        counter_lock = threading.Lock()

        def fake_browser_dev(account, *_a, **_kw):
            nonlocal active_browsers, max_concurrent_browsers
            with counter_lock:
                active_browsers += 1
                max_concurrent_browsers = max(max_concurrent_browsers, active_browsers)
            can_acquire_proto = eng._protocol_sem.acquire(blocking=False)
            if can_acquire_proto:
                eng._protocol_sem.release()
            proto_free_during_browser.append(can_acquire_proto)
            time.sleep(0.15)
            with counter_lock:
                active_browsers -= 1
            return {"status": "authorized", "user_code": "ABCD-EFGH9", "client": "codex"}

        with (
            patch("workbench.jobs.engine.authorize_device_code_via_protocol", side_effect=DeviceAuthNeedsBrowserError("sentinel")),
            patch("workbench.jobs.engine.run_browser_device_code_authorization", side_effect=fake_browser_dev),
        ):
            t = eng.submit_task(
                "device_auth",
                ["d1@icloud.com", "d2@icloud.com"],
                config={"user_code": "ABCD-EFGH9", "concurrency": 2, "auto_enable_setting": False},
            )
            self.assertTrue(eng.wait_for_task_completion(t["task_id"], timeout=5.0))

        self.assertEqual(max_concurrent_browsers, 1)
        self.assertEqual(proto_free_during_browser, [True, True])
        self.assertEqual(self.rt.tasks.get_task_detail(t["task_id"])["succeeded"], 2)

    def test_pipeline_locks_per_step_pool_without_holding_both_semaphores(self):
        eng = TaskEngine(self.rt.db, self.rt.bus, self.rt.proxies, protocol_limit=1, browser_limit=1)
        self.rt.accounts.upsert_account(MailAccount("p1@icloud.com", "", "", "", ""))
        self.rt.accounts.upsert_account(MailAccount("p2@icloud.com", "", "", "", ""))

        in_browser = threading.Event()
        proto_ran_concurrently = threading.Event()

        def fake_register(acct, *_a, **_kw):
            in_browser.set()
            # Wait for another protocol task to acquire the ONLY protocol_sem slot while we hold browser_sem!
            self.assertTrue(proto_ran_concurrently.wait(timeout=2.0), "Protocol pool was starved by pipeline browser step!")
            return {"access_token": "at-p1", "storage_state_json": '{"cookies":[]}'}

        eng.register_handler("liveness", lambda a, s, c, ev, log: (proto_ran_concurrently.set(), {"message": "ok"})[1])
        eng.register_handler("protocol_mfa", lambda a, s, c, ev, log: {"message": "mfa ok"})

        with patch("workbench.jobs.engine.run_browser_registration", side_effect=fake_register):
            t_pipe = eng.submit_task(
                "pipeline",
                ["p1@icloud.com"],
                config={"steps": ["register", "protocol_mfa"], "concurrency": 1},
            )
            self.assertTrue(in_browser.wait(timeout=2.0))
            t_proto = eng.submit_task("liveness", ["p2@icloud.com"], config={"concurrency": 1})
            self.assertTrue(eng.wait_for_task_completion(t_proto["task_id"], timeout=5.0))
            self.assertTrue(eng.wait_for_task_completion(t_pipe["task_id"], timeout=5.0))

        self.assertEqual(self.rt.tasks.get_task_detail(t_pipe["task_id"])["succeeded"], 1)
        self.assertEqual(self.rt.tasks.get_task_detail(t_proto["task_id"])["succeeded"], 1)

    def test_cancellable_lock_fast_batch_cancel_and_shutdown(self):
        emails = [f"u{i}@icloud.com" for i in range(25)]
        for em in emails:
            self.rt.accounts.upsert_account(MailAccount(em, "", "", "", ""))

        started = threading.Event()
        executed: list[str] = []

        def slow_handler(acct, _s, _c, stop_ev, _log):
            executed.append(acct.email)
            started.set()
            if stop_ev.wait(5.0):
                raise TaskCancelledError()
            return {"message": "ok"}

        self.rt.engine.register_handler("liveness", slow_handler)
        t = self.rt.engine.submit_task("liveness", emails, config={"concurrency": 2})
        self.assertTrue(started.wait(timeout=2.0))

        t0 = time.monotonic()
        self.rt.engine.cancel_task(t["task_id"])
        self.assertTrue(self.rt.engine.wait_for_task_completion(t["task_id"], timeout=3.0))
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.5)
        # Never executed all 25 items; unstarted items were skipped and bulk-cancelled
        self.assertLessEqual(len(executed), 4)
        det = self.rt.tasks.get_task_detail(t["task_id"])
        self.assertEqual(det["status"], "cancelled")
        self.assertEqual(det["cancelled"], 25)
        self.assertTrue(all(it["status"] == "cancelled" for it in det["items"]))

        # Verify _acquire_cancellable wakes promptly when lock is held
        busy_lock = threading.Lock()
        busy_lock.acquire()
        stop_ev = threading.Event()
        threading.Timer(0.1, stop_ev.set).start()
        t_wait = time.monotonic()
        try:
            with self.assertRaises(TaskCancelledError):
                TaskEngine._acquire_cancellable(busy_lock, stop_ev, step=0.05)
            self.assertLess(time.monotonic() - t_wait, 0.8)
        finally:
            busy_lock.release()

        # Verify shutdown cancels active task and joins thread
        started.clear()
        t2 = self.rt.engine.submit_task("liveness", ["u0@icloud.com"], config={"concurrency": 1})
        self.assertTrue(started.wait(timeout=2.0))
        self.rt.engine.shutdown(timeout=3.0)
        self.assertEqual(self.rt.engine.active_task_ids(), [])

    def test_proxy_retry_exponential_backoff_and_no_herosms_retry(self):
        self.rt.settings.set_many({"dynamic_proxies": "http://p1.local:8001\nhttp://p2.local:8002\nhttp://p3.local:8003"})
        self.rt.engine._proxy_retry_base_delay = 0.05
        self.rt.engine._proxy_retry_max_delay = 0.4

        @contextmanager
        def fake_open_chain(*, local_proxy="", dynamic_proxy="", use_pool=False, pool_key="dynamic_proxies", log=None):
            dp = self.rt.proxies.next_dynamic(pool_key) if use_pool else dynamic_proxy
            yield ProxyConfig(local_proxy=local_proxy, dynamic_proxy=dp, chain_url="")

        waits: list[float] = []

        class _SpyEvent(threading.Event):
            def wait(self, timeout=None):
                if timeout is not None:
                    waits.append(float(timeout))
                return False

        calls = {"n": 0}

        def flaky(_pcfg):
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("curl: (35) TLS connect error")
            return "ok"

        with patch.object(self.rt.proxies, "open_chain", side_effect=fake_open_chain):
            res = self.rt.engine._call_with_proxy_retry(
                local_proxy="",
                dynamic_proxy="",
                use_pool=True,
                pool_key="dynamic_proxies",
                max_retries=3,
                stop_event=_SpyEvent(),
                log=lambda _m: None,
                fn=flaky,
            )
        self.assertEqual(res, "ok")
        self.assertEqual(len(waits), 2)
        self.assertGreater(waits[1], waits[0])

        # HeroSMS exception must NOT be retried
        hero_calls = {"n": 0}

        def fail_hero(_pcfg):
            hero_calls["n"] += 1
            raise HeroSmsLowBalanceError("HeroSMS 429")

        with patch.object(self.rt.proxies, "open_chain", side_effect=fake_open_chain):
            with self.assertRaises(HeroSmsLowBalanceError):
                self.rt.engine._call_with_proxy_retry(
                    local_proxy="",
                    dynamic_proxy="",
                    use_pool=True,
                    pool_key="dynamic_proxies",
                    max_retries=3,
                    stop_event=threading.Event(),
                    log=lambda _m: None,
                    fn=fail_hero,
                )
        self.assertEqual(hero_calls["n"], 1)

    def test_runtime_startup_reconciles_token_exps_and_close_order(self):
        db_path = self.root / "lifecycle.db"
        rt1 = WorkbenchRuntime(db_path=db_path, auto_migrate_legacy=False, auto_backup=False)
        exp_ts = int(time.time()) + 7200
        jwt_tok = _fake_jwt(exp_ts)
        rt1.accounts.upsert_account(MailAccount("rec@icloud.com", "", "", "", ""))
        rt1.accounts.upsert_session("rec@icloud.com", {"access_token": jwt_tok})
        # Force stale token_exp=0 directly in DB to verify startup reconciliation
        with rt1.db.write_tx() as conn:
            conn.execute("UPDATE account_sessions SET token_exp = 0 WHERE email = ?", ("rec@icloud.com",))
        rt1.close()

        rt2 = WorkbenchRuntime(db_path=db_path, auto_migrate_legacy=False, auto_backup=False)
        try:
            sess = rt2.accounts.get_session("rec@icloud.com")
            self.assertEqual(sess["token_exp"], exp_ts)

            order: list[str] = []
            orig_stop = rt2.rt_keeper.stop
            orig_shutdown = rt2.engine.shutdown
            orig_close_all = rt2.db.close_all
            rt2.rt_keeper.stop = lambda *a, **kw: (order.append("rt_keeper.stop"), orig_stop(*a, **kw))[1]  # type: ignore[method-assign]
            rt2.engine.shutdown = lambda *a, **kw: (order.append("engine.shutdown"), orig_shutdown(*a, **kw))[1]  # type: ignore[method-assign]
            rt2.logs.close = lambda: order.append("logs.close")  # type: ignore[attr-defined]
            rt2.db.close_all = lambda: (order.append("db.close_all"), orig_close_all())[1]  # type: ignore[method-assign]
            rt2.close()
            self.assertEqual(order, ["rt_keeper.stop", "engine.shutdown", "logs.close", "db.close_all"])
        except Exception:
            rt2.close()
            raise


class RoutesAndRtKeeperTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.rt = WorkbenchRuntime(
            db_path=self.root / "routes_test.db",
            auto_migrate_legacy=False,
            auto_backup=False,
        )
        self.app = create_app(self.rt, web_dist_dir=self.root / "no_dist")
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.rt.close()
        self._tmp.cleanup()

    def test_precheck_proxies_and_codex_zip_close_thread_db(self):
        close_calls = {"n": 0}
        lock = threading.Lock()

        def spy_close():
            with lock:
                close_calls["n"] += 1

        with (
            patch.object(self.rt.proxies, "check_proxy_health", return_value={"success": True, "latency_ms": 10}),
            patch.object(self.rt.db, "close_current_thread", spy_close, create=True),
        ):
            r = self.client.post(
                "/api/settings/proxies/precheck",
                json={"proxies": ["http://p1.local:8001", "http://p2.local:8002"], "concurrency": 2},
            )
            self.assertEqual(r.status_code, 200)
        self.assertEqual(close_calls["n"], 2)

        # Also verify export-codex-zip closes thread DB connections
        close_calls["n"] = 0
        self.rt.accounts.upsert_account(MailAccount("cz1@icloud.com", "", "", "", ""))
        self.rt.accounts.upsert_account(MailAccount("cz2@icloud.com", "", "", "", ""))
        self.rt.accounts.upsert_session("cz1@icloud.com", {"access_token": _fake_jwt(int(time.time()) + 3600)})
        self.rt.accounts.upsert_session("cz2@icloud.com", {"access_token": _fake_jwt(int(time.time()) + 3600)})
        with (
            patch(
                "workbench.api.routes_accounts.generate_codex_auth_for_account",
                side_effect=lambda em, *_a, **_kw: {"filename": f"{em}.json", "content": "{}", "agent_runtime_id": "rt1"},
            ),
            patch.object(self.rt.db, "close_current_thread", spy_close, create=True),
        ):
            r_zip = self.client.post(
                "/api/accounts/export-codex-zip",
                json={
                    "emails": ["cz1@icloud.com", "cz2@icloud.com"],
                    "mode": "agent_identity",
                    "concurrency": 2,
                    "verify_task": False,
                },
            )
            self.assertEqual(r_zip.status_code, 200)
        self.assertEqual(close_calls["n"], 2)

    def test_rt_keeper_invalid_grant_cooldown_short_enable_delay_and_status_cache(self):
        self.rt.accounts.upsert_account(MailAccount("dead@icloud.com", "", "", "", "", openai_rt="rt_dead_1"))
        self.rt.accounts.upsert_session("dead@icloud.com", {"access_token": ""})

        # 1. invalid_grant during rt_refresh puts account into cooldown
        with patch(
            "workbench.jobs.engine.refresh_access_token_via_rt",
            side_effect=RtRefreshError("invalid_grant: token revoked", invalid_grant=True),
        ):
            t = self.rt.engine.submit_task("rt_refresh", ["dead@icloud.com"], config={"concurrency": 1})
            self.assertTrue(self.rt.engine.wait_for_task_completion(t["task_id"], timeout=5.0))

        due_after_fail, total_rt = self.rt.rt_keeper.find_due_emails()
        self.assertEqual(total_rt, 1)
        self.assertEqual(due_after_fail, [])
        st = self.rt.rt_keeper.get_status(force_refresh=True)
        self.assertEqual(st["cooldown_count"], 1)

        # Updating openai_rt to a new RT automatically lifts cooldown
        self.rt.accounts.update_account_fields("dead@icloud.com", openai_rt="rt_fresh_2")
        due_after_new_rt, _ = self.rt.rt_keeper.find_due_emails()
        self.assertEqual(due_after_new_rt, ["dead@icloud.com"])

        # 2. get_status() uses 3s cache (repeated /api/health calls don't re-scan DB)
        self.rt.rt_keeper.invalidate_cache()
        with patch.object(self.rt.rt_keeper, "find_due_emails", wraps=self.rt.rt_keeper.find_due_emails) as spy_due:
            r_h1 = self.client.get("/api/health")
            r_h2 = self.client.get("/api/health")
            self.assertEqual(r_h1.status_code, 200)
            self.assertEqual(r_h2.status_code, 200)
            self.assertEqual(spy_due.call_count, 1)

        # 3. Enabling rt_keeper at runtime schedules short-delay first scan instead of full interval_hours
        keeper = RtAutoRefreshKeeper(
            self.rt.db,
            self.rt.accounts,
            self.rt.settings,
            self.rt.engine,
            self.rt.bus,
            poll_interval_seconds=10.0,
            enable_delay_seconds=0.25,
            startup_delay_seconds=10.0,
        )
        close_called = threading.Event()
        with patch.object(self.rt.db, "close_current_thread", side_effect=lambda: close_called.set(), create=True):
            keeper.start()
            try:
                ran = threading.Event()
                orig_run = keeper.run_once

                def spy_run_once(*, force=False):
                    ran.set()
                    return {"ok": True, "triggered": False, "task_id": "", "candidate_count": 0, "message": "mocked"}

                keeper.run_once = spy_run_once  # type: ignore[method-assign]
                self.rt.settings.set_many({"rt_keeper_enabled": True, "rt_keeper_interval_hours": 12.0})
                keeper.notify_config_changed()
                self.assertTrue(ran.wait(timeout=2.0), "Enabling keeper at runtime should run after short delay, not 12h")
                keeper.run_once = orig_run  # type: ignore[method-assign]
            finally:
                keeper.stop(timeout=2.0)
        self.assertTrue(close_called.wait(timeout=1.0), "RT keeper loop must call db.close_current_thread() on exit")


if __name__ == "__main__":
    unittest.main()
