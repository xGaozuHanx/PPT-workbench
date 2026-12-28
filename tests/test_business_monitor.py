"""Unit and API tests for Option A BusinessMonitorKeeper (dashboard + read-only scheduled quota/liveness scans)."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from core.app_models import MailAccount
from workbench.api.app import create_app
from workbench.api.context import WorkbenchRuntime
from workbench.infra import ProxyService
from workbench.jobs import BusinessMonitorKeeper, EventBus, TaskEngine
from workbench.storage import AccountsRepo, SettingsRepo, WorkbenchDB


class BusinessMonitorUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = WorkbenchDB(Path(self._tmp.name) / "mon_test.db")
        self.accounts = AccountsRepo(self.db)
        self.settings = SettingsRepo(self.db)
        self.bus = EventBus()
        self.proxies = ProxyService(self.settings.get_all)
        self.engine = TaskEngine(self.db, self.bus, self.proxies, protocol_limit=2, browser_limit=1)
        self.monitor = BusinessMonitorKeeper(
            self.db,
            self.accounts,
            self.settings,
            self.engine,
            self.bus,
            poll_interval_seconds=0.5,
            enable_delay_seconds=0.5,
            startup_delay_seconds=0.5,
        )

    def tearDown(self) -> None:
        self.monitor.stop(timeout=2.0)
        self.engine.shutdown(timeout=2.0)
        self.db.close_all()
        self._tmp.cleanup()

    def _seed(self) -> None:
        now = int(time.time())
        # 1) Plus healthy
        self.accounts.upsert_account(
            MailAccount(
                email="healthy@plus.test",
                password="",
                client_id="",
                refresh_token="",
                raw="healthy@plus.test",
                account_type="plus",
                group="Plus主力",
                openai_rt="rt_healthy_1",
            )
        )
        self.accounts.upsert_session(
            "healthy@plus.test",
            {
                "access_token": "at_h",
                "liveness_status": "available",
                "plan_exp": now + 3 * 86400,
                "plan_expires_at": "2026-12-31T00:00:00Z",
                "quota_json": {
                    "allowed": True,
                    "limit_reached": False,
                    "summary_text": "5h 剩 85%",
                    "checked_at": "2026-12-28T16:00:00+09:00",
                    "primary_window": {"label": "5h", "remaining_percent": 85, "reset_at": now + 7200},
                },
            },
        )

        # 2) Team low quota (<20%)
        self.accounts.upsert_account(
            MailAccount(
                email="low@team.test",
                password="",
                client_id="",
                refresh_token="",
                raw="low@team.test",
                account_type="team",
                group="Team主力",
            )
        )
        self.accounts.upsert_session(
            "low@team.test",
            {
                "access_token": "at_l",
                "liveness_status": "available",
                "quota_json": {
                    "allowed": True,
                    "limit_reached": False,
                    "summary_text": "5h 剩 12%",
                    "primary_window": {"label": "5h", "remaining_percent": 12, "reset_at": now + 3600},
                },
            },
        )

        # 3) Plus limited with FUTURE reset_at (should be skipped by smart reset during scheduled scan)
        self.accounts.upsert_account(
            MailAccount(
                email="limited-future@plus.test",
                password="",
                client_id="",
                refresh_token="",
                raw="limited-future@plus.test",
                account_type="plus",
                group="Plus主力",
            )
        )
        self.accounts.upsert_session(
            "limited-future@plus.test",
            {
                "access_token": "at_lf",
                "liveness_status": "available",
                "quota_json": {
                    "allowed": False,
                    "limit_reached": True,
                    "summary_text": "已限流 (5h 剩 0%)",
                    "primary_window": {"label": "5h", "remaining_percent": 0, "reset_at": now + 1800},
                },
            },
        )

        # 4) Plus limited with PAST reset_at (due for smart reset recheck!)
        self.accounts.upsert_account(
            MailAccount(
                email="limited-due@plus.test",
                password="",
                client_id="",
                refresh_token="",
                raw="limited-due@plus.test",
                account_type="plus",
                group="Plus主力",
            )
        )
        self.accounts.upsert_session(
            "limited-due@plus.test",
            {
                "access_token": "at_ld",
                "liveness_status": "available",
                "quota_json": {
                    "allowed": False,
                    "limit_reached": True,
                    "summary_text": "已限流 (5h 剩 0%)",
                    "primary_window": {"label": "5h", "remaining_percent": 0, "reset_at": now - 120},
                },
            },
        )

        # 5) Free deactivated account (must NOT be auto-deleted or queried in paid quota scan)
        self.accounts.upsert_account(
            MailAccount(
                email="dead@free.test",
                password="",
                client_id="",
                refresh_token="",
                raw="dead@free.test",
                account_type="free",
                group="Free分组",
            )
        )
        self.accounts.upsert_session(
            "dead@free.test",
            {
                "access_token": "at_d",
                "liveness_status": "deactivated",
            },
        )

    def test_dashboard_aggregation_and_filtering(self) -> None:
        self._seed()
        dash = self.monitor.get_dashboard()

        live = dash["liveness_summary"]
        self.assertEqual(live["total"], 5)
        self.assertEqual(live["checked"], 5)
        self.assertEqual(live["available"], 4)
        self.assertEqual(live["deactivated"], 1)
        self.assertEqual(live["alive_rate_pct"], 80.0)
        self.assertEqual(live["with_rt"], 1)
        self.assertEqual(live["expiring_7d"], 1)

        qs = dash["quota_summary"]
        self.assertEqual(qs["checked"], 4)
        self.assertEqual(qs["healthy"], 1)
        self.assertEqual(qs["low"], 1)
        self.assertEqual(qs["limited"], 2)
        self.assertEqual(qs["reset_due_count"], 1)
        self.assertGreater(qs["next_reset_in_seconds"], 0)

        # Filter modes
        low_dash = self.monitor.get_dashboard(filter_mode="low_quota")
        self.assertEqual([it["email"] for it in low_dash["items"]], ["low@team.test"])

        lim_dash = self.monitor.get_dashboard(filter_mode="limited")
        self.assertEqual(len(lim_dash["items"]), 2)

        exp_dash = self.monitor.get_dashboard(filter_mode="expiring_soon")
        self.assertEqual([it["email"] for it in exp_dash["items"]], ["healthy@plus.test"])

        grp_dash = self.monitor.get_dashboard(group="Team主力")
        self.assertEqual(grp_dash["liveness_summary"]["total"], 1)
        self.assertEqual(grp_dash["items"][0]["email"], "low@team.test")

    def test_smart_reset_filtering_and_strict_readonly_task_submission(self) -> None:
        self._seed()
        # Smart reset skips future limited account during normal scheduled scan
        emails, matched, skipped = self.monitor.find_quota_candidates(
            groups=["Plus主力"], account_types=["plus"], respect_smart_reset=True
        )
        self.assertEqual(matched, 3)
        self.assertEqual(skipped, 1)
        self.assertEqual(set(emails), {"healthy@plus.test", "limited-due@plus.test"})

        # Smart reset only-due targets ONLY accounts whose reset_at has passed
        due_only, _, _ = self.monitor.find_quota_candidates(
            groups=["Plus主力"], account_types=["plus"], smart_reset_only_due=True
        )
        self.assertEqual(due_only, ["limited-due@plus.test"])

        # Intercept engine.submit_task to assert strict Option A read-only flags
        submitted: list[tuple[str, list[str], dict]] = []

        def fake_submit(kind: str, target_emails: list[str], *, config: dict | None = None):
            submitted.append((kind, list(target_emails), dict(config or {})))
            return {"task_id": f"{kind}-fake-1"}

        self.engine.submit_task = fake_submit  # type: ignore[method-assign]
        self.monitor.update_config(
            {
                "quota": {"enabled": True, "groups": ["Plus主力"], "account_types": ["plus"]},
                "liveness": {"enabled": True, "groups": ["Free分组"], "account_types": ["free"]},
            }
        )

        q_res = self.monitor.run_once("quota", force=False)
        self.assertTrue(q_res["triggered"])
        self.assertEqual(submitted[0][0], "quota_check")
        self.assertIs(submitted[0][2]["auto_relogin"], False)
        self.assertIs(submitted[0][2]["auto_delete_deactivated"], False)

        l_res = self.monitor.run_once("liveness", force=False)
        self.assertTrue(l_res["triggered"])
        self.assertEqual(submitted[1][0], "liveness")
        self.assertEqual(submitted[1][1], ["dead@free.test"])
        self.assertIs(submitted[1][2]["auto_relogin"], False)
        self.assertIs(submitted[1][2]["auto_delete_deactivated"], False)


class BusinessMonitorApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.rt = WorkbenchRuntime(
            db_path=Path(self._tmp.name) / "api_mon.db",
            auto_migrate_legacy=False,
            auto_backup=False,
        )
        self.app = create_app(self.rt)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.rt.close()
        self._tmp.cleanup()

    def test_monitor_routes_dashboard_config_and_trigger(self) -> None:
        r0 = self.client.get("/api/monitor/dashboard")
        self.assertEqual(r0.status_code, 200)
        body = r0.json()
        self.assertIn("liveness_summary", body)
        self.assertIn("quota_summary", body)
        self.assertIn("config", body)

        r1 = self.client.put(
            "/api/monitor/config",
            json={
                "quota": {"enabled": True, "interval_minutes": 45, "low_threshold_pct": 15, "groups": ["Plus"]},
                "liveness": {"enabled": False, "interval_hours": 6},
            },
        )
        self.assertEqual(r1.status_code, 200)
        cfg = r1.json()["config"]
        self.assertTrue(cfg["quota"]["enabled"])
        self.assertEqual(cfg["quota"]["interval_minutes"], 45)
        self.assertEqual(cfg["quota"]["low_threshold_pct"], 15)
        self.assertEqual(cfg["quota"]["groups"], ["Plus"])
        self.assertEqual(cfg["liveness"]["interval_hours"], 6.0)

        r2 = self.client.post("/api/monitor/run/quota", json={})
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.json()["triggered"])

        r_bad = self.client.post("/api/monitor/run/unknown", json={})
        self.assertEqual(r_bad.status_code, 400)


if __name__ == "__main__":
    unittest.main()
