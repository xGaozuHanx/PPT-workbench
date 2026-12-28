import unittest

from core.browser_session_registry import BrowserSessionRegistry


class _Closable:
    def __init__(self) -> None:
        self.close_count = 0

    def close(self) -> None:
        self.close_count += 1


def _session():
    return _Closable(), _Closable(), "proxy"


class BrowserSessionRegistryTests(unittest.TestCase):
    def test_replacement_closes_previous_session(self):
        registry = BrowserSessionRegistry(max_size=3, ttl_seconds=300)
        previous = _session()
        current = _session()

        registry["User@Example.com"] = previous
        registry["user@example.com"] = current

        self.assertEqual(previous[0].close_count, 1)
        self.assertEqual(previous[1].close_count, 1)
        self.assertIs(registry.get("USER@example.com"), current)

    def test_lru_eviction_closes_least_recently_used_session(self):
        registry = BrowserSessionRegistry(max_size=2, ttl_seconds=300)
        first = _session()
        second = _session()
        third = _session()

        registry["first"] = first
        registry["second"] = second
        self.assertIs(registry.get("first"), first)
        registry["third"] = third

        self.assertIsNone(registry.get("second"))
        self.assertEqual(second[0].close_count, 1)
        self.assertEqual(second[1].close_count, 1)
        self.assertEqual(len(registry), 2)

    def test_expired_session_is_closed_on_access(self):
        now = [10.0]
        registry = BrowserSessionRegistry(max_size=3, ttl_seconds=5, clock=lambda: now[0])
        value = _session()
        registry["account"] = value

        now[0] = 15.0

        self.assertIsNone(registry.get("account"))
        self.assertEqual(value[0].close_count, 1)
        self.assertEqual(value[1].close_count, 1)
        self.assertEqual(len(registry), 0)

    def test_pop_transfers_cleanup_ownership_to_caller(self):
        registry = BrowserSessionRegistry(max_size=3, ttl_seconds=300)
        value = _session()
        registry["account"] = value

        popped = registry.pop("account")

        self.assertIs(popped, value)
        self.assertEqual(value[0].close_count, 0)
        self.assertEqual(value[1].close_count, 0)

    def test_clear_closes_every_session(self):
        registry = BrowserSessionRegistry(max_size=3, ttl_seconds=300)
        sessions = [_session(), _session(), _session()]
        for index, value in enumerate(sessions):
            registry[str(index)] = value

        registry.close_all()

        self.assertEqual(len(registry), 0)
        for value in sessions:
            self.assertEqual(value[0].close_count, 1)
            self.assertEqual(value[1].close_count, 1)


if __name__ == "__main__":
    unittest.main()
