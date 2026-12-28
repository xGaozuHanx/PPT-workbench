import tempfile
import json
import unittest
from pathlib import Path

from core.app_state import StateStore


class StateStoreRoundTripTests(unittest.TestCase):
    def _store(self, tmp):
        base = Path(tmp)
        return StateStore(base / "state.json", data_dir=base, session_dir=base / "sessions",
                          schema_version=3, debounce_seconds=0)

    def test_session_split_out_of_state_and_restored(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._store(tmp).save({
                "updated_at": "2026-01-01T00:00:00",
                "accounts": [{"email": "a@x.com", "raw": "a@x.com----p----c----r"}],
                "session_results": {"a@x.com": {"access_token": "AT", "storage_state_json": "BIGSTATE"}},
            }, dirty_session_emails=None, flush=True)
            state_text = (Path(tmp) / "state.json").read_text(encoding="utf-8")
            self.assertNotIn("BIGSTATE", state_text)   # 大块不在 state.json
            self.assertIn("session_file", state_text)  # 只留索引
            session_files = list((Path(tmp) / "sessions").glob("*.json"))
            self.assertEqual(len(session_files), 1)
            self.assertIn("BIGSTATE", session_files[0].read_text(encoding="utf-8"))
            loaded = self._store(tmp).load()  # 重新加载能还原 session
            self.assertEqual(loaded["session_results"]["a@x.com"]["storage_state_json"], "BIGSTATE")
            self.assertEqual(loaded["session_results"]["a@x.com"]["access_token"], "AT")

    def test_session_index_rejects_lexical_parent_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "data"
            base.mkdir()
            (base / "state.json").write_text(json.dumps({
                "schema_version": 3,
                "session_results": {"a@x.com": {"session_file": "../outside.json"}},
            }), encoding="utf-8")
            (root / "outside.json").write_text(json.dumps({"payload": {"access_token": "outside"}}), encoding="utf-8")
            store = self._store(base)

            loaded = store.load()

            self.assertEqual(loaded["session_results"], {})
            self.assertTrue(any("路径越界" in warning for warning in store.warnings))

    def test_state_json_is_compact(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._store(tmp).save({"updated_at": "t", "accounts": [{"email": "a@x.com"}],
                                   "session_results": {}}, None, flush=True)
            state_text = (Path(tmp) / "state.json").read_text(encoding="utf-8")
            self.assertNotIn('\n  "', state_text)  # 紧凑输出：无两空格缩进

    def test_storage_state_drops_only_statsig_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage_state = json.dumps({
                "cookies": [{"name": "session", "value": "COOKIE"}],
                "origins": [{
                    "origin": "https://auth.example.test",
                    "localStorage": [
                        {"name": "statsig.cached.evaluations.1", "value": "X" * 1000},
                        {"name": "keep-me", "value": "important"},
                    ],
                }],
            })
            self._store(tmp).save({
                "updated_at": "t",
                "accounts": [],
                "session_results": {"a@x.com": {"access_token": "AT", "storage_state_json": storage_state}},
            }, None, flush=True)
            session_file = next((Path(tmp) / "sessions").glob("*.json"))
            payload = json.loads(session_file.read_text(encoding="utf-8"))["payload"]
            compacted = json.loads(payload["storage_state_json"])
            self.assertEqual(compacted["cookies"][0]["value"], "COOKIE")
            self.assertEqual(compacted["origins"][0]["localStorage"], [
                {"name": "keep-me", "value": "important"},
            ])

    def test_recovers_session_file_wrapper_embedded_in_account_raw(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wrapper = {
                "email": "a@x.com",
                "updated_at": "2026-01-01T00:00:00",
                "payload": {
                    "access_token": "AT",
                    "session_json": "SESSION",
                    "storage_state_json": "STATE",
                },
            }
            (base / "state.json").write_text(json.dumps({
                "schema_version": 3,
                "accounts": [{"email": "a@x.com", "raw": json.dumps(wrapper)}],
                "session_results": {},
            }), encoding="utf-8")

            store = self._store(tmp)
            loaded = store.load()

            self.assertEqual(loaded["accounts"][0]["raw"], "")
            self.assertEqual(loaded["session_results"]["a@x.com"]["storage_state_json"], "STATE")
            self.assertEqual(store.embedded_session_recovery_count, 1)
            self.assertEqual(store.embedded_session_cleanup_count, 1)
            self.assertEqual(store.recovered_session_emails, {"a@x.com"})

    def test_embedded_session_never_overwrites_active_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = self._store(tmp)
            store.save({
                "accounts": [],
                "session_results": {"a@x.com": {"access_token": "CURRENT"}},
            }, None, flush=True)
            state = json.loads((base / "state.json").read_text(encoding="utf-8"))
            state["accounts"] = [{
                "email": "a@x.com",
                "raw": json.dumps({"email": "a@x.com", "payload": {"access_token": "STALE"}}),
            }]
            (base / "state.json").write_text(json.dumps(state), encoding="utf-8")

            loaded = self._store(tmp).load()

            self.assertEqual(loaded["session_results"]["a@x.com"]["access_token"], "CURRENT")
            self.assertEqual(loaded["accounts"][0]["raw"], "")

    def test_flush_merges_sessions_waiting_in_debounce_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = StateStore(
                base / "state.json",
                data_dir=base,
                session_dir=base / "sessions",
                schema_version=3,
                debounce_seconds=0.2,
            )
            initial = {
                "updated_at": "1",
                "accounts": [],
                "session_results": {
                    "a@x.com": {"access_token": "A1"},
                    "b@x.com": {"access_token": "B1"},
                },
            }
            store.save(initial, None, flush=True)
            pending = {
                **initial,
                "updated_at": "2",
                "session_results": {
                    "a@x.com": {"access_token": "A2"},
                    "b@x.com": {"access_token": "B1"},
                },
            }
            store.save(pending, {"a@x.com"}, flush=False)
            latest = {
                **pending,
                "updated_at": "3",
                "session_results": {
                    "a@x.com": {"access_token": "A2"},
                    "b@x.com": {"access_token": "B2"},
                },
            }
            store.save(latest, {"b@x.com"}, flush=True)
            loaded = StateStore(
                base / "state.json",
                data_dir=base,
                session_dir=base / "sessions",
                schema_version=3,
            ).load()
            self.assertEqual(loaded["session_results"]["a@x.com"]["access_token"], "A2")
            self.assertEqual(loaded["session_results"]["b@x.com"]["access_token"], "B2")


if __name__ == "__main__":
    unittest.main()
