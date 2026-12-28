import unittest

from adapters import proxy_core


class ProxyCoreLogicTests(unittest.TestCase):
    def test_normalize_empty(self):
        self.assertEqual(proxy_core.normalize_proxy_url(""), "")

    def test_normalize_keeps_scheme(self):
        self.assertEqual(proxy_core.normalize_proxy_url("socks5://1.2.3.4:1080"), "socks5://1.2.3.4:1080")

    def test_normalize_host_port_user_pass(self):
        self.assertEqual(proxy_core.normalize_proxy_url("1.2.3.4:8000:user:pass"),
                         "http://user:pass@1.2.3.4:8000")

    def test_normalize_user_pass_host_port(self):
        self.assertEqual(proxy_core.normalize_proxy_url("user:pass:1.2.3.4:8000"),
                         "http://user:pass@1.2.3.4:8000")

    def test_normalize_reverse_at_form(self):
        self.assertEqual(proxy_core.normalize_proxy_url("1.2.3.4:8000@user:pass"),
                         "http://user:pass@1.2.3.4:8000")

    def test_normalize_default_scheme(self):
        self.assertEqual(proxy_core.normalize_proxy_url("1.2.3.4:8000", "https"),
                         "https://1.2.3.4:8000")

    def test_normalize_traffic_region_credentials_as_socks5h(self):
        self.assertEqual(
            proxy_core.normalize_proxy_url("proxy.example:3010:user-region-VN:pass"),
            "socks5h://user-region-VN:pass@proxy.example:3010",
        )

    def test_explicit_http_scheme_overrides_traffic_inference(self):
        value = "http://user-region-VN:pass@proxy.example:3010"
        self.assertEqual(proxy_core.normalize_proxy_url(value), value)

    def test_parse_regions(self):
        self.assertEqual(proxy_core.parse_provider_regions("JP, us; de"), ("JP", "US", "DE"))

    def test_parse_regions_dedup(self):
        self.assertEqual(proxy_core.parse_provider_regions("JP JP US"), ("JP", "US"))

    def test_parse_regions_empty_raises(self):
        with self.assertRaises(ValueError):
            proxy_core.parse_provider_regions("")

    def test_parse_regions_invalid_raises(self):
        with self.assertRaises(ValueError):
            proxy_core.parse_provider_regions("USA")

    def test_api_url_sets_query(self):
        url = proxy_core.provider_api_request_url("http://api.x.com/get?token=t", "jp", 5, 2)
        self.assertIn("region=JP", url)
        self.assertIn("num=2", url)
        self.assertIn("time=5", url)
        self.assertTrue(url.startswith("http://api.x.com/get"))

    def test_api_url_clamps_duration(self):
        self.assertIn("time=120", proxy_core.provider_api_request_url("http://api.x.com/g", "JP", 999))

    def test_api_url_empty_raises(self):
        with self.assertRaises(ValueError):
            proxy_core.provider_api_request_url("", "JP", 5)

    def test_api_url_non_http_raises(self):
        with self.assertRaises(ValueError):
            proxy_core.provider_api_request_url("ftp://x/y", "JP", 5)

    def test_exit_country(self):
        self.assertEqual(proxy_core.proxy_exit_country("JP/东京"), "JP")
        self.assertEqual(proxy_core.proxy_exit_country("tokyo jp"), "JP")
        self.assertEqual(proxy_core.proxy_exit_country("检测失败"), "")

    def test_chain_label(self):
        label = proxy_core.format_proxy_chain_label("http://1.2.3.4", "http://5.6.7.8")
        self.assertIn("本地=", label)
        self.assertIn("动态=http://5.6.7.8", label)
        self.assertIn("直连", proxy_core.format_proxy_chain_label("", ""))


if __name__ == "__main__":
    unittest.main()
