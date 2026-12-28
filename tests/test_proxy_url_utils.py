import unittest

from core import proxy_url_utils as U


class ProxyUrlUtilsModuleTests(unittest.TestCase):
    NAMES = ("normalize_proxy_url", "format_proxy_chain_label", "parse_provider_regions",
             "provider_api_request_url", "proxy_exit_country", "parse_provider_api_proxies",
             "random_provider_sid")

    def test_module_exposes_functions(self):
        for name in self.NAMES:
            self.assertTrue(callable(getattr(U, name, None)), name)

    def test_proxy_core_reexports_same_objects(self):
        from adapters import proxy_core
        for name in self.NAMES:
            self.assertIs(getattr(proxy_core, name), getattr(U, name), name)


if __name__ == "__main__":
    unittest.main()
