"""Unit tests for workbench.infra.proxy_service (pool rotation, circuit breaker, status, config helpers)."""
from __future__ import annotations

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from workbench.infra.proxy_service import (
    ProxyService,
    build_hero_sms_provider_from_settings,
    parse_proxy_lines,
)


class ProxyServiceHelpersTests(unittest.TestCase):
    def test_parse_proxy_lines_ignores_comments_blanks_and_deduplicates(self):
        raw = (
            "\n"
            "# comment line\n"
            "  http://127.0.0.1:8001  \n"
            "http://127.0.0.1:8002\n"
            "http://127.0.0.1:8001\n"
            "   # another comment\n"
            "socks5://user:pass@10.0.0.5:1080\n"
        )
        parsed = parse_proxy_lines(raw)
        self.assertEqual(
            parsed,
            [
                "http://127.0.0.1:8001",
                "http://127.0.0.1:8002",
                "socks5://user:pass@10.0.0.5:1080",
            ],
        )
        self.assertEqual(parse_proxy_lines(""), [])
        self.assertEqual(parse_proxy_lines(None), [])

    def test_build_hero_sms_config_helper(self):
        self.assertIsNone(build_hero_sms_provider_from_settings({}))
        provider = build_hero_sms_provider_from_settings(
            {
                "hero_sms_api_key": "hero-key",
                "hero_sms_max_price": "bad-float",
                "hero_sms_default_country": "73",
                "hero_sms_min_balance": "1.25",
                "hero_sms_auto_lowest_price": False,
                "hero_sms_prefer_country_lowest_tier": False,
            }
        )
        self.assertIsNotNone(provider)
        self.assertEqual(provider.config.api_key, "hero-key")
        self.assertEqual(provider.config.max_price, 0.0)
        self.assertEqual(provider.config.default_country, 73)
        self.assertAlmostEqual(provider.config.min_balance, 1.25)
        self.assertFalse(provider.config.auto_lowest_price)
        self.assertFalse(provider.config.prefer_country_lowest_tier)


class ProxyServiceUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings: dict = {
            "local_proxy": "http://127.0.0.1:7890",
            "dynamic_proxies": (
                "http://node-a.local:8001\n"
                "http://node-b.local:8002\n"
                "http://node-c.local:8003\n"
            ),
            "register_proxies": "http://reg-1.local:9001\nhttp://reg-2.local:9002\n",
            "proxy_cooldown_threshold": 2,
            "proxy_cooldown_seconds": 60,
        }
        self.svc = ProxyService(lambda: self.settings)

    def test_round_robin_separate_pool_keys_override_and_empty_pool(self):
        picks = [self.svc.next_dynamic("dynamic_proxies") for _ in range(5)]
        self.assertEqual(
            picks,
            [
                "http://node-a.local:8001",
                "http://node-b.local:8002",
                "http://node-c.local:8003",
                "http://node-a.local:8001",
                "http://node-b.local:8002",
            ],
        )
        # Separate pool key keeps its own round-robin cursor
        reg_picks = [self.svc.next_dynamic("register_proxies") for _ in range(3)]
        self.assertEqual(
            reg_picks,
            ["http://reg-1.local:9001", "http://reg-2.local:9002", "http://reg-1.local:9001"],
        )
        # Override bypasses pool rotation
        self.assertEqual(
            self.svc.next_dynamic("dynamic_proxies", override="http://override.local:8888"),
            "http://override.local:8888",
        )
        # Missing / empty pool returns empty string
        self.assertEqual(self.svc.next_dynamic("nonexistent_pool"), "")

    def test_circuit_breaker_cooldown_skip_all_cooled_fallback_and_expiry_recovery(self):
        now = [1_700_000_000.0]
        with patch("workbench.infra.proxy_service.time.time", side_effect=lambda: now[0]):
            # First failure below threshold=2 -> not cooled
            self.assertFalse(self.svc.record_failure("http://node-a.local:8001", "timeout 1"))
            # Second consecutive failure -> enters 60s cooldown
            self.assertTrue(self.svc.record_failure("http://node-a.local:8001", "timeout 2"))

            # Subsequent picks skip node-a
            picks = [self.svc.next_dynamic() for _ in range(4)]
            self.assertNotIn("http://node-a.local:8001", picks)
            self.assertEqual(set(picks), {"http://node-b.local:8002", "http://node-c.local:8003"})

            # Cool down node-b (until +30s) and node-c (until +90s); node-a expires at +60s
            now[0] += 1.0
            self.assertTrue(
                self.svc.record_failure("http://node-b.local:8002", "err", threshold=1, cooldown_seconds=30.0)
            )
            self.assertTrue(
                self.svc.record_failure("http://node-c.local:8003", "err", threshold=1, cooldown_seconds=90.0)
            )

            # All nodes cooling -> fallback picks soonest-to-expire (node-b at +31s)
            self.assertEqual(self.svc.next_dynamic(), "http://node-b.local:8002")

            # Advance clock past node-b expiry (+35s) -> node-b recovers naturally
            now[0] += 35.0
            self.assertEqual(self.svc.next_dynamic(), "http://node-b.local:8002")
            st = self.svc.pool_health_status()
            self.assertEqual(st["total"], 3)
            self.assertEqual(st["healthy"], 1)
            self.assertEqual(st["cooling_down"], 2)

            # record_success immediately clears failure streak and cooldown on node-c
            self.svc.record_success("http://node-c.local:8003")
            st2 = self.svc.pool_health_status()
            self.assertEqual(st2["healthy"], 2)
            self.assertEqual(st2["cooling_down"], 1)
            by_proxy = {it["proxy"]: it for it in st2["items"]}
            self.assertEqual(by_proxy["http://node-c.local:8003"]["successes"], 1)
            self.assertEqual(by_proxy["http://node-c.local:8003"]["consecutive_failures"], 0)
            self.assertEqual(by_proxy["http://node-c.local:8003"]["last_error"], "")
            self.assertFalse(by_proxy["http://node-c.local:8003"]["cooling_down"])

    def test_reset_cooldowns_single_and_all_and_status_report(self):
        now = [1_700_000_000.0]
        with patch("workbench.infra.proxy_service.time.time", side_effect=lambda: now[0]):
            self.svc.record_failure("http://node-a.local:8001", "tls reset", threshold=1, cooldown_seconds=120.0)
            self.svc.record_failure("http://node-b.local:8002", "502 bad gateway", threshold=1, cooldown_seconds=90.0)

            st = self.svc.pool_health_status()
            self.assertEqual(st["pool_key"], "dynamic_proxies")
            self.assertEqual(st["cooling_down"], 2)
            by_proxy = {it["proxy"]: it for it in st["items"]}
            self.assertEqual(by_proxy["http://node-a.local:8001"]["cooldown_remaining_s"], 120)
            self.assertEqual(by_proxy["http://node-a.local:8001"]["last_error"], "tls reset")

            # Reset unknown single node -> 0
            self.assertEqual(self.svc.reset_cooldowns("http://unknown.local:9999"), 0)
            # Reset one node -> 1
            self.assertEqual(self.svc.reset_cooldowns("http://node-a.local:8001"), 1)
            self.assertEqual(self.svc.pool_health_status()["cooling_down"], 1)

            # Reset remaining -> 1
            self.assertEqual(self.svc.reset_cooldowns(), 1)
            self.assertEqual(self.svc.pool_health_status()["cooling_down"], 0)
            self.assertEqual(self.svc.pool_health_status()["healthy"], 3)

    def test_local_proxy_open_chain_and_check_proxy_health(self):
        self.assertEqual(self.svc.local_proxy(), "http://127.0.0.1:7890")
        self.assertEqual(self.svc.local_proxy("http://127.0.0.1:10809"), "http://127.0.0.1:10809")

        captured_args: list[tuple[str, str]] = []

        @contextmanager
        def fake_chain(lp: str, dp: str, _say):
            captured_args.append((lp, dp))
            yield SimpleNamespace(url="http://127.0.0.1:54321")

        with patch("workbench.infra.proxy_service.ProxyChainServer", side_effect=fake_chain):
            with self.svc.open_chain(use_pool=True) as cfg:
                self.assertEqual(cfg.local_proxy, "http://127.0.0.1:7890")
                self.assertEqual(cfg.dynamic_proxy, "http://node-a.local:8001")
                self.assertEqual(cfg.chain_url, "http://127.0.0.1:54321")
        self.assertEqual(captured_args, [("http://127.0.0.1:7890", "http://node-a.local:8001")])

        fake_health = SimpleNamespace(
            success=True,
            ip="1.2.3.4",
            country="US",
            region="CA",
            city="Los Angeles",
            timezone="America/Los_Angeles",
            org="ISP",
            chatgpt_status=200,
            stripe_status=200,
            failed_stage="",
            error="",
            summary="OK",
        )
        with patch("workbench.infra.proxy_service.detect_proxy_health", return_value=fake_health) as mock_det:
            res = self.svc.check_proxy_health("http://127.0.0.1:7890", check_stripe=True)
        mock_det.assert_called_once_with("http://127.0.0.1:7890", check_stripe=True)
        self.assertTrue(res["success"])
        self.assertEqual(res["ip"], "1.2.3.4")
        self.assertEqual(res["country"], "US")
        self.assertEqual(res["stripe_status"], 200)


if __name__ == "__main__":
    unittest.main()
