import threading
import time
import unittest
from unittest.mock import Mock, patch

import requests

from adapters.hero_sms import (
    HERO_SMS_OPENAI_SERVICE,
    Activation,
    HeroSmsClient,
    HeroSmsConfig,
    HeroSmsLowBalanceError,
    HeroSmsPhoneProvider,
    _DELAYED_CANCEL_QUEUE,
    get_hero_sms_client,
    reset_hero_sms_caches,
)


class HeroSmsPriceTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_hero_sms_caches()

    def tearDown(self) -> None:
        reset_hero_sms_caches()
    @patch("adapters.hero_sms.requests.get")
    def test_request_error_masks_api_key(self, request_get):
        response = requests.Response()
        response.status_code = 409
        response.url = "https://hero-sms.com/stubs/handler_api.php?api_key=secret-key&action=setStatus"
        error = requests.HTTPError(
            "409 Client Error for url: https://hero-sms.com/stubs/handler_api.php?api_key=secret-key&action=setStatus",
            response=response,
        )
        request_get.side_effect = error
        logs = []
        client = HeroSmsClient(HeroSmsConfig(api_key="secret-key"), logs.append)

        with self.assertRaisesRegex(requests.HTTPError, r"api_key=\*\*\*"):
            client.get_balance()

        self.assertNotIn("secret-key", logs[0])

    def test_standard_price_response_selects_lowest_in_stock_country(self):
        client = HeroSmsClient(HeroSmsConfig(api_key="test"))
        client._request = Mock(return_value={
            "6": {"dr": {"cost": 0.12, "count": 5}},
            "50": {"dr": {"cost": 0.08, "count": 2}},
            "48": {"dr": {"cost": 0.03, "count": 0}},
        })

        quote = client.get_lowest_price(service="dr", country=0)

        self.assertIsNotNone(quote)
        self.assertEqual(quote.country, 50)
        self.assertEqual(quote.price, 0.08)
        self.assertEqual(quote.count, 2)
        client._request.assert_called_once_with("getPrices", {"service": "dr"})

    def test_country_and_max_price_filter_quotes(self):
        client = HeroSmsClient(HeroSmsConfig(api_key="test", max_price=0.1))
        client._request = Mock(return_value={
            "data": [
                {"countryId": 6, "service": "dr", "price": 0.12, "quantity": 5},
                {"countryId": 50, "service": "dr", "price": 0.08, "quantity": 2},
            ]
        })

        self.assertIsNone(client.get_lowest_price(service="dr", country=6))
        quote = client.get_lowest_price(service="dr", country=50)
        self.assertIsNotNone(quote)
        self.assertEqual(quote.price, 0.08)

    def test_lowest_price_can_exclude_failed_countries(self):
        client = HeroSmsClient(HeroSmsConfig(api_key="test"))
        client._request = Mock(return_value={
            "4": {"dr": {"cost": 0.03, "count": 5}},
            "50": {"dr": {"cost": 0.08, "count": 2}},
        })

        quote = client.get_lowest_price(service="dr", country=0, excluded_countries={4})

        self.assertIsNotNone(quote)
        self.assertEqual(quote.country, 50)

    def test_auto_price_acquisition_uses_quote_country_and_price(self):
        client = HeroSmsClient(HeroSmsConfig(api_key="test"))
        client._request = Mock(side_effect=[
            {"175": {"dr": {"cost": 0.09, "count": 4}}},
            {
                "activationId": "123",
                "phoneNumber": "+15550001111",
                "countryCode": 175,
                "activationCost": 0.09,
            },
        ])

        activation = client.get_number_at_lowest_price(service="dr", country=0)

        self.assertIsNotNone(activation)
        self.assertEqual(activation.activation_id, "123")
        self.assertEqual(activation.cost, 0.09)
        self.assertEqual(
            client._request.call_args_list[1].args,
            ("getNumberV2", {"service": "dr", "country": "175", "maxPrice": "0.09"}),
        )

    @patch.object(HeroSmsClient, "get_number")
    @patch("adapters.hero_sms.requests.get")
    def test_get_number_v2_http_404_falls_back_to_legacy(self, request_get, get_number):
        response = requests.Response()
        response.status_code = 404
        response.url = "https://hero-sms.com/stubs/handler_api.php"
        request_get.return_value = response
        expected = Activation("1", "+10000000000", "dr", 0, 0.0)
        get_number.return_value = expected
        client = HeroSmsClient(HeroSmsConfig(api_key="test"))

        actual = client.get_number_v2(service="dr", country=0, max_price=0.1)

        self.assertIs(actual, expected)
        get_number.assert_called_once_with(service="dr", country=0, max_price=0.1)

    def test_provider_can_disable_automatic_price_lookup(self):
        config = HeroSmsConfig(api_key="test", auto_lowest_price=False)
        provider = HeroSmsPhoneProvider(config)
        provider.client.get_number_v2 = Mock(return_value=Activation("1", "+100", "dr", 0, 0.2))
        provider.client.get_number_at_lowest_price = Mock()

        self.assertEqual(provider.get_phone_number(), "+100")
        provider.client.get_number_at_lowest_price.assert_not_called()

    def test_non_openai_service_is_rejected_before_api_request(self):
        client = HeroSmsClient(HeroSmsConfig(api_key="test"))
        client._request = Mock()

        with self.assertRaisesRegex(ValueError, "仅允许购买 OpenAI 服务"):
            client.get_number_v2(service="go", country=0)

        client._request.assert_not_called()

    def test_legacy_config_service_is_migrated_to_openai(self):
        config = HeroSmsConfig(api_key="test", default_service="go")

        self.assertEqual(config.default_service, HERO_SMS_OPENAI_SERVICE)

    def test_get_balance_parses_amount_and_raises_on_error(self):
        client = HeroSmsClient(HeroSmsConfig(api_key="test"))
        client._request = Mock(return_value="ACCESS_BALANCE:15.6319")
        self.assertAlmostEqual(client.get_balance(), 15.6319, places=4)

        client._request = Mock(return_value="BAD_KEY")
        with self.assertRaisesRegex(RuntimeError, "BAD_KEY"):
            client.get_balance()

    def test_get_countries_and_quotes_summary_sorted_by_stock_and_price(self):
        client = HeroSmsClient(HeroSmsConfig(api_key="test"))
        client._request = Mock(side_effect=[
            {
                "4": {"id": 4, "chn": "菲律宾", "eng": "Philippines", "visible": 1},
                "73": {"id": 73, "chn": "巴西", "eng": "Brazil", "visible": 1},
                "187": {"id": 187, "chn": "美国（物理)", "eng": "USA", "visible": 1},
                "999": {"id": 999, "chn": "隐藏国", "eng": "Hidden", "visible": 0},
            },
            {
                "73": {"dr": {"cost": 0.045, "count": 500}},
                "4": {"dr": {"cost": 0.025, "count": 1200}},
            },
        ])

        rows = client.get_country_quotes_summary(service="dr", max_price=0.03)
        self.assertEqual([r["id"] for r in rows], [4, 73, 187])
        self.assertEqual(rows[0]["name"], "菲律宾")
        self.assertTrue(rows[0]["in_stock"])
        self.assertTrue(rows[0]["within_cap"])
        self.assertEqual(rows[1]["name"], "巴西")
        self.assertFalse(rows[1]["within_cap"])
        self.assertFalse(rows[2]["in_stock"])
        self.assertIsNone(rows[2]["price"])

    def test_provider_balance_floor_and_country_lowest_tier_decoupling(self):
        # 1. Specific country (>0) with auto_lowest_price=False still picks lowest tier in that country
        cfg = HeroSmsConfig(api_key="test", default_country=73, auto_lowest_price=False, prefer_country_lowest_tier=True)
        provider = HeroSmsPhoneProvider(cfg)
        provider.client.get_number_at_lowest_price = Mock(return_value=Activation("9", "+5511999", "dr", 73, 0.045))
        provider.client.get_number_v2 = Mock()
        self.assertEqual(provider.get_phone_number(), "+5511999")
        provider.client.get_number_at_lowest_price.assert_called_once()
        provider.client.get_number_v2.assert_not_called()

        # 2. Balance below min_balance raises HeroSmsLowBalanceError before requesting number
        cfg_low = HeroSmsConfig(api_key="test", default_country=73, min_balance=2.0)
        p_low = HeroSmsPhoneProvider(cfg_low)
        p_low.client.get_balance = Mock(return_value=1.25)
        p_low.client.get_number_at_lowest_price = Mock()
        with self.assertRaises(HeroSmsLowBalanceError):
            p_low.get_phone_number()
        p_low.client.get_number_at_lowest_price.assert_not_called()

    def test_stale_retail_price_no_numbers_steps_up_to_free_price_tier_and_caches_v2_404(self):
        resp_404 = requests.Response()
        resp_404.status_code = 404
        resp_404.url = "https://hero-sms.com/stubs/handler_api.php"
        err_404 = requests.HTTPError("404 Not Found", response=resp_404)

        client = HeroSmsClient(HeroSmsConfig(api_key="test", default_country=73, max_price=0.2))
        client._request = Mock(side_effect=[
            {"73": {"dr": {"cost": 0.0585, "count": 944187}}},  # getPrices -> stale retail_price
            err_404,  # getNumberV2 -> 404 (cached once)
            "NO_NUMBERS",  # getNumber(maxPrice=0.0585) -> sold out
            {
                "0": {
                    "country": 73,
                    "price": 0.0767,
                    "retail_price": 0.0585,
                    "count": 944187,
                    "freePriceMap": {"0.0767": 9729, "0.0856": 9833, "0.2500": 99999},
                }
            },  # getTopCountriesByService(freePrice=true)
            "ACCESS_NUMBER:998877:5511999998888",  # getNumber(maxPrice=0.0767) -> skips getNumberV2!
        ])

        act = client.get_number_at_lowest_price(service="dr", country=73)
        self.assertIsNotNone(act)
        self.assertEqual(act.activation_id, "998877")
        self.assertEqual(act.phone_number, "5511999998888")
        self.assertAlmostEqual(act.cost, 0.0767, places=4)
        self.assertFalse(client._v2_supported)
        # Verify final call went straight to getNumber with 0.0767 (no second getNumberV2 404)
        self.assertEqual(
            client._request.call_args_list[-1].args,
            ("getNumber", {"service": "dr", "country": "73", "maxPrice": "0.0767"}),
        )

    @patch("adapters.hero_sms.requests.get")
    def test_request_error_masks_api_key_in_request_and_response_urls(self, request_get):
        req = requests.Request(
            "GET",
            "https://hero-sms.com/stubs/handler_api.php?api_key=ultra-secret-999&action=getBalance",
        ).prepare()
        response = requests.Response()
        response.status_code = 500
        response.url = "https://hero-sms.com/stubs/handler_api.php?api_key=ultra-secret-999&action=getBalance"
        response.request = req
        error = requests.HTTPError(
            "500 Server Error for url: https://hero-sms.com/stubs/handler_api.php?api_key=ultra-secret-999&action=getBalance",
            request=req,
            response=response,
        )
        request_get.side_effect = error

        client = HeroSmsClient(HeroSmsConfig(api_key="ultra-secret-999"), lambda _m: None)
        with self.assertRaises(requests.HTTPError) as ctx:
            client.get_balance()

        exc = ctx.exception
        self.assertNotIn("ultra-secret-999", str(exc))
        self.assertNotIn("ultra-secret-999", exc.request.url)
        self.assertNotIn("ultra-secret-999", exc.response.url)
        self.assertIn("api_key=***", exc.request.url)
        self.assertIn("api_key=***", exc.response.url)

    def test_singleton_factory_and_shared_v2_404_cache_across_instances(self):
        c1 = get_hero_sms_client("key-A", base_url="https://hero-sms.com/stubs/handler_api.php")
        c2 = get_hero_sms_client("key-A", base_url="https://hero-sms.com/stubs/handler_api.php")
        c3 = get_hero_sms_client("key-B", base_url="https://hero-sms.com/stubs/handler_api.php")
        self.assertIs(c1, c2)
        self.assertIsNot(c1, c3)

        # Marking v2 unsupported on one client is shared by newly constructed HeroSmsClient on same base_url
        resp_404 = requests.Response()
        resp_404.status_code = 404
        resp_404.url = "https://hero-sms.com/stubs/handler_api.php"
        c1._request = Mock(side_effect=[requests.HTTPError("404", response=resp_404), "ACCESS_NUMBER:101:55110001"])
        act1 = c1.get_number_v2(service="dr", country=73)
        self.assertIsNotNone(act1)
        self.assertFalse(c1._v2_supported)

        fresh = HeroSmsClient(HeroSmsConfig(api_key="key-B"))
        self.assertFalse(fresh._v2_supported)
        fresh._request = Mock(return_value="ACCESS_NUMBER:102:55110002")
        act2 = fresh.get_number_v2(service="dr", country=73)
        self.assertIsNotNone(act2)
        fresh._request.assert_called_once_with("getNumber", {"service": "dr", "country": "73"})

    def test_ttl_cache_and_force_refresh_for_balance_prices_and_top_countries(self):
        client = HeroSmsClient(HeroSmsConfig(api_key="cache-key"), lambda _m: None)
        client._request = Mock(
            side_effect=[
                "ACCESS_BALANCE:10.5",
                "ACCESS_BALANCE:9.2",
                {"73": {"dr": {"cost": 0.05, "count": 100}}},
                {"73": {"dr": {"cost": 0.06, "count": 50}}},
                {"0": {"country": 73, "price": 0.05, "count": 100}},
                {"0": {"country": 73, "price": 0.07, "count": 80}},
            ]
        )

        # get_balance cached within TTL, force_refresh bypasses
        self.assertAlmostEqual(client.get_balance(), 10.5)
        self.assertAlmostEqual(client.get_balance(), 10.5)
        self.assertEqual(client._request.call_count, 1)
        self.assertAlmostEqual(client.get_balance(force_refresh=True), 9.2)
        self.assertEqual(client._request.call_count, 2)

        # get_prices cached within TTL, force_refresh bypasses
        q1 = client.get_price_quotes(service="dr", country=73)
        q2 = client.get_price_quotes(service="dr", country=73)
        self.assertEqual(q1[0].price, 0.05)
        self.assertEqual(q2[0].price, 0.05)
        self.assertEqual(client._request.call_count, 3)
        q3 = client.get_price_quotes(service="dr", country=73, force_refresh=True)
        self.assertEqual(q3[0].price, 0.06)
        self.assertEqual(client._request.call_count, 4)

        # get_top_countries_by_service cached within TTL, force_refresh bypasses
        t1 = client.get_top_countries_by_service(service="dr")
        t2 = client.get_top_countries_by_service(service="dr")
        self.assertEqual(t1["0"]["price"], 0.05)
        self.assertEqual(t2["0"]["price"], 0.05)
        self.assertEqual(client._request.call_count, 5)
        t3 = client.get_top_countries_by_service(service="dr", force_refresh=True)
        self.assertEqual(t3["0"]["price"], 0.07)
        self.assertEqual(client._request.call_count, 6)

    @patch("adapters.hero_sms.requests.get")
    def test_http_429_triggers_backoff_and_auto_retries(self, request_get):
        resp_429 = requests.Response()
        resp_429.status_code = 429
        resp_429.headers["Retry-After"] = "0.05"
        resp_429.url = "https://hero-sms.com/stubs/handler_api.php?api_key=k429&action=getBalance"

        resp_ok = requests.Response()
        resp_ok.status_code = 200
        resp_ok._content = b"ACCESS_BALANCE:42.0"
        resp_ok.url = "https://hero-sms.com/stubs/handler_api.php"

        request_get.side_effect = [resp_429, resp_ok]
        logs: list[str] = []
        client = HeroSmsClient(HeroSmsConfig(api_key="k429"), logs.append)
        client._rate_limiter.min_interval = 0.01
        try:
            bal = client.get_balance()
        finally:
            client._rate_limiter.min_interval = 0.25

        self.assertAlmostEqual(bal, 42.0)
        self.assertEqual(request_get.call_count, 2)
        self.assertTrue(any("429" in m for m in logs))

    def test_cancel_activation_defers_early_window_and_409_then_executes_due(self):
        logs: list[str] = []
        client = HeroSmsClient(HeroSmsConfig(api_key="cancel-key"), logs.append)
        client._request = Mock(return_value="ACCESS_CANCEL")

        # 1) Bought 5s ago (<125s): immediately queued without wasting an early API call
        buy_ts = time.time() - 5.0
        client.activations["act-early"] = Activation("act-early", "+5511999", "dr", 73, 0.05, created_at=buy_ts)
        self.assertTrue(client.cancel_activation("act-early"))
        client._request.assert_not_called()
        self.assertIn("act-early", _DELAYED_CANCEL_QUEUE.pending_ids())
        retry_at = _DELAYED_CANCEL_QUEUE.get_retry_at("act-early")
        self.assertIsNotNone(retry_at)
        self.assertAlmostEqual(retry_at, buy_ts + 125.0, delta=1.0)

        # Simulate time reaching due window -> delayed worker processes setStatus(8)
        done = _DELAYED_CANCEL_QUEUE.process_due_now(now=buy_ts + 130.0)
        self.assertEqual(done, 1)
        client._request.assert_called_once_with("setStatus", {"id": "act-early", "status": "8"})
        self.assertNotIn("act-early", _DELAYED_CANCEL_QUEUE.pending_ids())

        # 2) Older activation returning HTTP 409 or EARLY_CANCEL_DENIED also gets queued
        resp_409 = requests.Response()
        resp_409.status_code = 409
        resp_409.url = "https://hero-sms.com/stubs/handler_api.php"
        client._request = Mock(side_effect=[requests.HTTPError("409 Conflict", response=resp_409), "ACCESS_CANCEL"])
        old_ts = time.time() - 200.0
        client.activations["act-409"] = Activation("act-409", "+5511888", "dr", 73, 0.05, created_at=old_ts)
        self.assertTrue(client.cancel_activation("act-409"))
        self.assertIn("act-409", _DELAYED_CANCEL_QUEUE.pending_ids())
        due_ts = _DELAYED_CANCEL_QUEUE.get_retry_at("act-409") or (time.time() + 200.0)
        self.assertEqual(_DELAYED_CANCEL_QUEUE.process_due_now(now=due_ts + 1.0), 1)
        self.assertEqual(client._request.call_count, 2)

    def test_wait_for_code_respects_stop_event_and_retries_transient_429(self):
        client = HeroSmsClient(HeroSmsConfig(api_key="wait-key"), lambda _m: None)
        client.activations["a1"] = Activation("a1", "+15550001", "dr", 187, 0.1, created_at=time.time())

        # 1) Cancels immediately when stop_event is set
        ev = threading.Event()
        ev.set()
        client._request = Mock(return_value="STATUS_WAIT_CODE")
        self.assertIsNone(client.wait_for_code("a1", timeout=30, interval=5, stop_event=ev))
        client._request.assert_not_called()

        # 2) Recovers from transient HTTP 429 during polling without aborting
        resp_429 = requests.Response()
        resp_429.status_code = 429
        resp_429.headers["Retry-After"] = "0.05"
        client._request = Mock(
            side_effect=[
                requests.HTTPError("429 Too Many Requests", response=resp_429),
                "STATUS_OK:654321",
            ]
        )
        code = client.wait_for_code("a1", timeout=5, interval=0.05, stop_event=threading.Event())
        self.assertEqual(code, "654321")
        self.assertEqual(client._request.call_count, 2)


if __name__ == "__main__":
    unittest.main()
