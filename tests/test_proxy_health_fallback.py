import unittest

from adapters.app_common import _detect_link_proxy_exits_concurrently
from adapters.proxy_core import detect_proxy_health


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls = []
        self.proxies = {}
        self.trust_env = True

    def get(self, url, **_kwargs):
        self.urls.append(url)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class ProxyHealthFallbackTests(unittest.TestCase):
    def test_web_login_skips_stripe_but_still_checks_exit_and_chatgpt(self):
        session = FakeSession([
            FakeResponse(200, {"ip": "198.51.100.10", "country": "JP"}),
            FakeResponse(200, {}),
        ])

        result = detect_proxy_health("http://example.test:8000", session=session, check_stripe=False)

        self.assertTrue(result.success)
        self.assertEqual(result.country, "JP")
        self.assertEqual(result.chatgpt_status, 200)
        self.assertEqual(len(session.urls), 2)
        self.assertFalse(any("stripe.com" in url for url in session.urls))

    def test_skipping_stripe_does_not_hide_chatgpt_connectivity_failure(self):
        session = FakeSession([
            FakeResponse(200, {"ip": "198.51.100.10", "country": "JP"}),
            TimeoutError("fixture ChatGPT timeout"),
        ])

        result = detect_proxy_health("http://example.test:8000", session=session, check_stripe=False)

        self.assertFalse(result.success)
        self.assertEqual(result.failed_stage, "ChatGPT")
        self.assertEqual(len(session.urls), 2)

    def test_registration_default_still_requires_stripe_connectivity(self):
        session = FakeSession([
            FakeResponse(200, {"ip": "198.51.100.10", "country": "JP"}),
            FakeResponse(200, {}),
            FakeResponse(503, {}),
        ])

        result = detect_proxy_health("http://example.test:8000", session=session)

        self.assertFalse(result.success)
        self.assertEqual(result.failed_stage, "Stripe")
        self.assertEqual(len(session.urls), 3)

    def test_ipinfo_timeout_falls_back_to_ipwho(self):
        session = FakeSession([
            TimeoutError("ipinfo timed out"),
            FakeResponse(200, {
                "ip": "198.51.100.10",
                "country_code": "TR",
                "region": "Istanbul",
                "city": "Istanbul",
                "timezone": {"id": "Europe/Istanbul"},
                "connection": {"org": "Example Network"},
            }),
            FakeResponse(200, {}),
            FakeResponse(401, {}),
        ])

        result = detect_proxy_health("http://example.test:8000", session=session)

        self.assertTrue(result.success)
        self.assertEqual(result.country, "TR")
        self.assertEqual(result.timezone, "Europe/Istanbul")
        self.assertEqual(session.urls[:2], ["https://ipinfo.io/json", "https://ipwho.is/"])

    def test_country_is_is_used_after_two_timeouts(self):
        session = FakeSession([
            TimeoutError("ipinfo timed out"),
            TimeoutError("ipwho timed out"),
            FakeResponse(200, {"ip": "198.51.100.11", "country": "US"}),
            FakeResponse(403, {}),
            FakeResponse(401, {}),
        ])

        result = detect_proxy_health("http://example.test:8000", session=session)

        self.assertTrue(result.success)
        self.assertEqual(result.country, "US")
        self.assertEqual(session.urls[:3], [
            "https://ipinfo.io/json",
            "https://ipwho.is/",
            "https://api.country.is/",
        ])

    def test_reused_followup_proxy_is_checked_once(self):
        calls = []

        def detect(proxy_url):
            calls.append(proxy_url)
            return "198.51.100.1 US" if proxy_url == "create" else "198.51.100.2 TR"

        exits = _detect_link_proxy_exits_concurrently(
            detect,
            lambda _message: None,
            "create",
            "followup",
            "followup",
            False,
            lambda _value: False,
        )

        self.assertEqual(sorted(calls), ["create", "followup"])
        self.assertEqual(exits["followup"], exits["approve"])

    def test_expected_region_continues_to_business_endpoint_checks(self):
        session = FakeSession([
            TimeoutError("ipinfo timed out"),
            TimeoutError("ipwho timed out"),
            TimeoutError("country lookup timed out"),
            FakeResponse(200, {}),
            FakeResponse(401, {}),
        ])

        result = detect_proxy_health(
            "http://example.test:8000",
            session=session,
            expected_country="US",
        )

        self.assertTrue(result.success)
        self.assertEqual(result.country, "US")
        self.assertEqual(result.chatgpt_status, 200)
        self.assertEqual(result.stripe_status, 401)
        self.assertIn("provider-selector", result.org)


if __name__ == "__main__":
    unittest.main()
