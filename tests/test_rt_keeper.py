"""Unit tests for workbench.jobs.rt_keeper (RtAutoRefreshKeeper)."""
from __future__ import annotations

import base64
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.app_models import MailAccount
from workbench.jobs.event_bus import EventBus
from workbench.jobs.rt_keeper import RtAutoRefreshKeeper
from workbench.storage import AccountsRepo, SettingsRepo, WorkbenchDB


def _make_jwt(exp: int) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"RS256"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class _FakeEngine:
    def __init__(self) -> None:
        self._listeners: list = []
        self.active_ids: list[str] = []
        self.submitted: list[tuple[str, list[str], dict]] = []
        self.submit_event = threading.Event()
        self._seq = 0

    def add_rt_invalid_listener(self, fn) -> None:
        self._listeners.append(fn)

    def emit_rt_invalid(self, email: str, rt_value: str, reason: str) -> None:
        for fn in list(self._listeners):
            fn(email, rt_value, reason)

    def active_task_ids(self) -> list[str]:
        return list(self.active_ids)

    def submit_task(self, kind: str, emails: list[str], config: dict | None = None) -> dict:
        self._seq += 1
        tid = f"{kind}-fake-{self._seq}"
        self.submitted.append((kind, list(emails), dict(config or {})))
        self.submit_event.set()
        return {"task_id": tid}


class RtAutoRefreshKeeperTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "rt_keeper_test.db"
        self.db = WorkbenchDB(self.db_path)
        self.accounts = AccountsRepo(self.db)
        self.settings = SettingsRepo(self.db)
        self.bus = EventBus()
        self.engine = _FakeEngine()

    def tearDown(self) -> None:
        self.db.close_current_thread()
        self._tmp.cleanup()

    def _add_account(self, email: str, *, rt: str = "", exp_offset: int | None = None) -> None:
        self.accounts.upsert_account(MailAccount(email, "", "", "", "", openai_rt=rt))
        if exp_offset is not None:
            at = _make_jwt(int(time.time()) + exp_offset)
            self.accounts.upsert_session(email, {"access_token": at})

    def _keeper(self, **kwargs) -> RtAutoRefreshKeeper:
        return RtAutoRefreshKeeper(
            self.db,
            self.accounts,
            self.settings,
            self.engine,  # type: ignore[arg-type]
            self.bus,
            **kwargs,
        )

    def test_find_due_emails_selects_missing_expired_and_expiring_soon_only(self):
        self._add_account("missing_at@test.com", rt="rt_1")
        self._add_account("expired@test.com", rt="rt_2", exp_offset=-600)
        self._add_account("soon@test.com", rt="rt_3", exp_offset=3600 * 6)
        self._add_account("fresh@test.com", rt="rt_4", exp_offset=3600 * 72)
        self._add_account("no_rt@test.com", rt="", exp_offset=-600)
        self._add_account("bad_prefix@test.com", rt="not_rt_token", exp_offset=-600)

        keeper = self._keeper()
        due, total_rt = keeper.find_due_emails(lead_hours=24.0)
        self.assertEqual(total_rt, 4)
        self.assertEqual(due, ["missing_at@test.com", "expired@test.com", "soon@test.com"])

    def test_run_once_respects_enabled_flag_force_and_active_rt_dedup(self):
        self._add_account("due1@test.com", rt="rt_a")
        keeper = self._keeper()

        # Disabled & force=False -> skipped
        r_off = keeper.run_once(force=False)
        self.assertTrue(r_off["ok"])
        self.assertFalse(r_off["triggered"])
        self.assertEqual(len(self.engine.submitted), 0)

        # Active rt_refresh task -> skipped even with force=True
        self.engine.active_ids = ["rt_refresh-busy-1"]
        r_busy = keeper.run_once(force=True)
        self.assertFalse(r_busy["triggered"])
        self.assertEqual(r_busy["task_id"], "rt_refresh-busy-1")
        self.assertEqual(len(self.engine.submitted), 0)

        # Idle + force=True -> submits rt_refresh task and logs
        self.engine.active_ids = []
        self.settings.set_many({"rt_keeper_concurrency": 3, "auto_use_proxy_pool": True})
        r_go = keeper.run_once(force=True)
        self.assertTrue(r_go["triggered"])
        self.assertEqual(r_go["candidate_count"], 1)
        self.assertEqual(r_go["task_id"], "rt_refresh-fake-1")
        self.assertEqual(len(self.engine.submitted), 1)
        kind, emails, cfg = self.engine.submitted[0]
        self.assertEqual(kind, "rt_refresh")
        self.assertEqual(emails, ["due1@test.com"])
        self.assertEqual(cfg["concurrency"], 3)
        self.assertTrue(cfg["use_proxy_pool"])
        self.assertEqual(cfg["source"], "rt_keeper")
        logs = self.bus.recent_events(event_type="log")
        self.assertTrue(any("RT定时续期" in e["data"]["message"] for e in logs))

    def test_invalid_grant_24h_cooldown_and_immediate_lift_on_rt_rotation(self):
        self._add_account("cool@test.com", rt="rt_dead_001")
        keeper = self._keeper(invalid_rt_cooldown_seconds=86400.0)

        # Trigger via registered engine invalid-RT listener
        self.engine.emit_rt_invalid("COOL@test.com", "rt_dead_001", "invalid_grant")

        due_skip, total_rt = keeper.find_due_emails(lead_hours=24.0)
        self.assertEqual(total_rt, 1)
        self.assertEqual(due_skip, [])

        due_all, _ = keeper.find_due_emails(lead_hours=24.0, include_cooled_down=True)
        self.assertEqual(due_all, ["cool@test.com"])

        st = keeper.get_status(force_refresh=True)
        self.assertEqual(st["cooldown_count"], 1)
        self.assertEqual(st["due_count"], 0)

        # run_once notes skipped cooldown count
        r_skip = keeper.run_once(force=True)
        self.assertFalse(r_skip["triggered"])
        self.assertIn("冷却中的失效 RT", r_skip["message"])

        # Replacing RT lifts cooldown immediately
        self.accounts.update_account_fields("cool@test.com", openai_rt="rt_rotated_002")
        due_after_rotate, _ = keeper.find_due_emails(lead_hours=24.0)
        self.assertEqual(due_after_rotate, ["cool@test.com"])
        self.assertEqual(keeper.get_status(force_refresh=True)["cooldown_count"], 0)

        # Cooldown expires naturally after 24h
        base_now = 1_800_000_000.0
        with patch("workbench.jobs.rt_keeper.time.time", return_value=base_now):
            keeper.mark_rt_invalid("cool@test.com", "rt_rotated_002", reason="invalid_grant")
            self.assertEqual(keeper.find_due_emails(lead_hours=24.0)[0], [])

        with patch("workbench.jobs.rt_keeper.time.time", return_value=base_now + 86401.0):
            self.assertEqual(keeper.find_due_emails(lead_hours=24.0)[0], ["cool@test.com"])
            self.assertEqual(keeper.get_status(force_refresh=True)["cooldown_count"], 0)

        # Manual clear_rt_invalid lifts cooldown
        keeper.mark_rt_invalid("cool@test.com", "rt_rotated_002", reason="invalid_grant")
        keeper.clear_rt_invalid("cool@test.com")
        self.assertEqual(keeper.find_due_emails(lead_hours=24.0)[0], ["cool@test.com"])

    def test_notify_config_changed_schedules_short_delay_and_clears_on_disable(self):
        keeper = self._keeper(enable_delay_seconds=15.0)
        self.assertEqual(keeper._next_run_ts, 0.0)

        # Enabling at runtime schedules now + 15s (not full interval_hours)
        self.settings.set_many({"rt_keeper_enabled": True, "rt_keeper_interval_hours": 12.0})
        before = time.time()
        keeper.notify_config_changed()
        after = time.time()

        self.assertGreaterEqual(keeper._next_run_ts, before + 14.5)
        self.assertLessEqual(keeper._next_run_ts, after + 15.5)
        self.assertTrue(keeper._wake_event.is_set())

        # Calling notify_config_changed again when already scheduled preserves existing _next_run_ts
        scheduled_ts = keeper._next_run_ts
        keeper.notify_config_changed()
        self.assertEqual(keeper._next_run_ts, scheduled_ts)

        # Disabling clears _next_run_ts back to 0
        self.settings.set_many({"rt_keeper_enabled": False})
        keeper.notify_config_changed()
        self.assertEqual(keeper._next_run_ts, 0.0)
        self.assertEqual(keeper.get_status(force_refresh=True)["next_run_at"], "")

    def test_get_status_3s_cache_and_invalidation(self):
        self._add_account("cache@test.com", rt="rt_cache")
        keeper = self._keeper(status_cache_ttl=3.0)
        calls = {"n": 0}
        orig_find = keeper.find_due_emails

        def counted_find(*args, **kwargs):
            calls["n"] += 1
            return orig_find(*args, **kwargs)

        mono_now = [1000.0]
        with (
            patch.object(keeper, "find_due_emails", side_effect=counted_find),
            patch("workbench.jobs.rt_keeper.time.monotonic", side_effect=lambda: mono_now[0]),
        ):
            s1 = keeper.get_status()
            self.assertEqual(calls["n"], 1)
            self.assertEqual(s1["due_count"], 1)

            # Within 3s TTL -> served from cache without re-querying DB
            mono_now[0] = 1002.5
            s2 = keeper.get_status()
            self.assertEqual(calls["n"], 1)
            self.assertEqual(s2["due_count"], 1)

            # Mutating returned dict does not corrupt cached dict
            s2["due_count"] = 999
            self.assertEqual(keeper.get_status()["due_count"], 1)
            self.assertEqual(calls["n"], 1)

            # force_refresh bypasses cache
            keeper.get_status(force_refresh=True)
            self.assertEqual(calls["n"], 2)

            # Past 3s TTL -> refreshes automatically
            mono_now[0] = 1005.6
            keeper.get_status()
            self.assertEqual(calls["n"], 3)

            # invalidate_cache forces next read to refresh
            keeper.invalidate_cache()
            keeper.get_status()
            self.assertEqual(calls["n"], 4)

    def test_background_loop_executes_scheduled_scan_and_stops_cleanly(self):
        self._add_account("bg@test.com", rt="rt_bg_1")
        self.settings.set_many({"rt_keeper_enabled": True, "rt_keeper_interval_hours": 6.0})
        keeper = self._keeper(
            poll_interval_seconds=0.2,
            startup_delay_seconds=0.1,
            enable_delay_seconds=0.1,
        )
        keeper.start()
        try:
            self.assertTrue(keeper.get_status(force_refresh=True)["running"])
            self.assertTrue(
                self.engine.submit_event.wait(timeout=5.0),
                "Background RT keeper loop should submit due rt_refresh task",
            )
            self.assertEqual(self.engine.submitted[0][0], "rt_refresh")
            self.assertEqual(self.engine.submitted[0][1], ["bg@test.com"])
        finally:
            keeper.stop(timeout=3.0)
        self.assertFalse(keeper.get_status(force_refresh=True)["running"])

    def test_read_config_clamps_invalid_and_out_of_range_settings(self):
        self.settings.set_many(
            {
                "rt_keeper_enabled": True,
                "rt_keeper_interval_hours": "not-a-number",
                "rt_keeper_lead_hours": 9999,
                "rt_keeper_concurrency": 99,
            }
        )
        keeper = self._keeper()
        cfg = keeper._read_config()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["interval_hours"], 6.0)
        self.assertEqual(cfg["lead_hours"], 168.0)
        self.assertEqual(cfg["concurrency"], 4)


if __name__ == "__main__":
    unittest.main()
