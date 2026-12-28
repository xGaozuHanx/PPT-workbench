"""Runtime hygiene tests: SyntaxWarning gate, bounded CDN cache, lazy iCloud capture,
fingerprint orphan cleanup, maintenance linkage, dead constant removal, and quality configs.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import tomllib
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

from adapters import app_common
from adapters import icloud_auth_capture
from engines.protocol_login_core import fingerprint_store
from engines.register_worker_pkg import infra as rw_infra
from workbench.api.context import build_default_maintenance_hooks
from workbench.storage import AccountsRepo, SQLiteBackupManager, WorkbenchDB


REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeContext:
    def __init__(self) -> None:
        self.events: dict[str, list] = {}
        self.pages: list = []

    def on(self, event: str, handler) -> None:
        self.events.setdefault(event, []).append(handler)


class SyntaxWarningAndConfigHygieneTests(unittest.TestCase):
    def test_repo_business_python_has_zero_syntax_warnings(self) -> None:
        exclude_dirs = {
            ".venv",
            ".git",
            ".backups",
            "__pycache__",
            "node_modules",
            "web",
            "extras",
            "state_data",
            "artifacts",
            "build",
            "dist",
        }
        checked = 0
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            for path in sorted(REPO_ROOT.rglob("*.py")):
                rel_parts = path.relative_to(REPO_ROOT).parts
                if any(part in exclude_dirs for part in rel_parts):
                    continue
                src = path.read_text(encoding="utf-8", errors="replace")
                compile(src, str(path), "exec")
                checked += 1
        self.assertGreater(checked, 50)

    def test_app_common_removed_legacy_desktop_constants_and_hardcoded_paths(self) -> None:
        removed = (
            "DEFAULT_PAYPAL_EXTENSION_DIR",
            "AUDIO_DEFAULT_DEVICE_LABEL",
            "STATE_SAVE_DEBOUNCE_SECONDS",
            "MAX_LOG_RECORDS_PER_VIEW",
            "MAX_TOTAL_LOG_RECORDS",
            "ACCOUNT_VIEW_COLUMNS",
            "ACCOUNT_SORT_LABELS",
            "ACCOUNT_STAGE_FILTERS",
            "configure_process_dpi_awareness",
        )
        for name in removed:
            self.assertFalse(hasattr(app_common, name), f"Dead legacy symbol still present: {name}")

        # Active symbols must remain available
        for active in (
            "ACCOUNT_DEFAULT_GROUP",
            "ACCOUNT_OUTLOOK_GROUP",
            "ACCOUNT_ICLOUD_GROUP",
            "STATE_DATA_DIR",
            "KEPT_REGISTER_BROWSER_SESSIONS",
            "AUTH_NETWORK_ERROR_STATUS",
        ):
            self.assertTrue(hasattr(app_common, active), f"Active symbol missing: {active}")

    def test_dependency_and_quality_gate_configs_valid(self) -> None:
        req = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertNotIn("sounddevice", req.lower())
        for pkg in ("fastapi", "uvicorn", "curl_cffi", "playwright", "cryptography", "requests"):
            self.assertIn(pkg, req)

        req_dev = (REPO_ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
        for pkg in ("pytest", "ruff", "mypy"):
            self.assertIn(pkg, req_dev)

        pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        ruff_select = set(pyproject["tool"]["ruff"]["lint"]["select"])
        for rule in ("E", "F", "W", "UP", "B"):
            self.assertIn(rule, ruff_select)
        self.assertIn("pytest", pyproject["tool"])

        check_ps1 = (REPO_ROOT / "scripts" / "check.ps1").read_text(encoding="utf-8")
        self.assertNotIn("&&", check_ps1)
        self.assertIn("SyntaxWarning", check_ps1)
        self.assertIn("unittest discover", check_ps1)
        self.assertIn("tsc --noEmit", check_ps1)


class AuthCdnStaticCacheBoundedTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self._tmp.name) / "auth_cdn_cache"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_get_actively_unlinks_expired_disk_files(self) -> None:
        cache = rw_infra._AuthCdnStaticCache(self.cache_dir, ttl_seconds=60.0)
        url = "https://auth-cdn.oaistatic.com/assets/app.abc123.js"
        self.assertTrue(cache.put(url, "application/javascript", "*", b"console.log(1);"))
        meta_path, bin_path = cache._paths(url)
        self.assertTrue(meta_path.is_file())
        self.assertTrue(bin_path.is_file())

        # Backdate meta timestamp beyond TTL and clear memory cache
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["ts"] = time.time() - 3600.0
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        cache._mem.clear()

        self.assertIsNone(cache.get(url))
        self.assertFalse(meta_path.exists())
        self.assertFalse(bin_path.exists())

    def test_put_enforces_entry_count_lru_eviction(self) -> None:
        cache = rw_infra._AuthCdnStaticCache(self.cache_dir, max_disk_entries=3, max_disk_bytes=10 * 1024 * 1024)
        base = time.time() - 100.0
        urls = [f"https://auth-cdn.oaistatic.com/assets/f{i}.js" for i in range(4)]

        for i in range(3):
            self.assertTrue(cache.put(urls[i], "application/javascript", "*", f"body-{i}".encode()))
            m_path, b_path = cache._paths(urls[i])
            os.utime(m_path, (base + i * 10, base + i * 10))
            os.utime(b_path, (base + i * 10, base + i * 10))

        # Touch f0 via disk get() so f0 becomes most recently used and f1 becomes oldest
        cache._mem.clear()
        self.assertIsNotNone(cache.get(urls[0]))

        # Adding f3 should evict f1 (oldest LRU), keeping f0, f2, f3
        self.assertTrue(cache.put(urls[3], "application/javascript", "*", b"body-3"))

        self.assertTrue(cache._paths(urls[0])[1].exists())
        self.assertFalse(cache._paths(urls[1])[1].exists())
        self.assertFalse(cache._paths(urls[1])[0].exists())
        self.assertTrue(cache._paths(urls[2])[1].exists())
        self.assertTrue(cache._paths(urls[3])[1].exists())

    def test_put_enforces_disk_byte_cap_via_env_override(self) -> None:
        # Each entry is ~1000B body + ~160B meta (~1160B); cap at 2600B => at most 2 entries
        with patch.dict(os.environ, {"AUTH_CDN_CACHE_MAX_DISK_BYTES": "2600", "AUTH_CDN_CACHE_MAX_DISK_ENTRIES": "800"}):
            cache = rw_infra._AuthCdnStaticCache(self.cache_dir)
            base = time.time() - 100.0
            urls = [f"https://auth-cdn.oaistatic.com/assets/b{i}.js" for i in range(4)]
            for i, url in enumerate(urls):
                self.assertTrue(cache.put(url, "application/javascript", "*", b"X" * 1000))
                m_path, b_path = cache._paths(url)
                if i < 3:
                    os.utime(m_path, (base + i * 10, base + i * 10))
                    os.utime(b_path, (base + i * 10, base + i * 10))

        remaining_bins = list(self.cache_dir.glob("*.bin"))
        self.assertLessEqual(len(remaining_bins), 2)
        total_bytes = sum(p.stat().st_size for p in self.cache_dir.iterdir() if p.is_file())
        self.assertLessEqual(total_bytes, 2600)
        # Newest entry is always protected
        self.assertTrue(cache._paths(urls[3])[1].exists())

    def test_prune_expired_and_oversized_cleans_expired_orphans_and_excess(self) -> None:
        cache = rw_infra._AuthCdnStaticCache(self.cache_dir, ttl_seconds=60.0)
        now = time.time()

        # Put all 4 entries first (put() triggers automatic prune, so backdate after puts)
        u_exp = "https://auth-cdn.oaistatic.com/assets/expired.js"
        cache.put(u_exp, "application/javascript", "*", b"old")
        live_urls = [f"https://auth-cdn.oaistatic.com/assets/live{i}.js" for i in range(3)]
        for i, url in enumerate(live_urls):
            cache.put(url, "application/javascript", "*", b"live-data")
            mp, bp = cache._paths(url)
            os.utime(mp, (now - 30 + i * 5, now - 30 + i * 5))
            os.utime(bp, (now - 30 + i * 5, now - 30 + i * 5))

        # Backdate u_exp beyond TTL
        m_exp, _b_exp = cache._paths(u_exp)
        meta = json.loads(m_exp.read_text(encoding="utf-8"))
        meta["ts"] = now - 500.0
        m_exp.write_text(json.dumps(meta), encoding="utf-8")

        # Drop 1 orphan .bin without .json
        (self.cache_dir / "deadbeef_orphan.bin").write_bytes(b"orphan-bytes")

        stats = cache.prune_expired_and_oversized(max_disk_entries=2)
        self.assertEqual(stats["expired_removed"], 1)
        self.assertEqual(stats["orphan_removed"], 1)
        self.assertEqual(stats["evicted_removed"], 1)
        self.assertEqual(stats["total_removed"], 3)
        self.assertEqual(stats["remaining_entries"], 2)
        self.assertGreater(stats["bytes_freed"], 0)


class ICloudAuthCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_default_disabled_returns_none_and_creates_no_files(self) -> None:
        ctx = _FakeContext()
        logs: list[str] = []
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ICLOUD_AUTH_CAPTURE", None)
            cap = icloud_auth_capture.install_icloud_auth_capture(
                ctx,
                email_addr="demo@icloud.com",
                artifact_root=self.root,
                chatgpt_base_url="https://chatgpt.com",
                chatgpt_paths={"/api/auth/session"},
                log=logs.append,
            )
        self.assertIsNone(cap)
        self.assertEqual(ctx.events, {})
        self.assertFalse((self.root / "artifacts" / "icloud_auth_capture").exists())

    def test_enabled_delays_file_creation_until_first_real_event(self) -> None:
        ctx = _FakeContext()
        logs: list[str] = []
        cap = icloud_auth_capture.install_icloud_auth_capture(
            ctx,
            email_addr="demo@icloud.com",
            artifact_root=self.root,
            chatgpt_base_url="https://chatgpt.com",
            chatgpt_paths={"/api/auth/session"},
            log=logs.append,
            enabled=True,
        )
        self.assertIsNotNone(cap)
        assert cap is not None
        cap_path = Path(cap.path)
        # Lazy creation: file must not exist until a real event is written
        self.assertFalse(cap_path.exists())
        self.assertFalse(cap_path.parent.exists())

        cap.append_record({"event": "response", "status": 200, "path": "/api/auth/session"})
        self.assertTrue(cap_path.is_file())
        lines = cap_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["event"], "response")

    def test_env_var_enables_capture(self) -> None:
        ctx = _FakeContext()
        with patch.dict(os.environ, {"ICLOUD_AUTH_CAPTURE": "1"}):
            cap = icloud_auth_capture.install_icloud_auth_capture(
                ctx,
                email_addr="env@icloud.com",
                artifact_root=self.root,
                chatgpt_base_url="https://chatgpt.com",
                chatgpt_paths={"/api/auth/session"},
                log=lambda _m: None,
            )
        self.assertIsNotNone(cap)
        assert cap is not None
        self.assertFalse(Path(cap.path).exists())

    def test_prune_capture_files_removes_empty_shells_and_rotates_by_mtime(self) -> None:
        cap_dir = self.root / "artifacts" / "icloud_auth_capture"
        cap_dir.mkdir(parents=True, exist_ok=True)
        now = time.time()

        # Two empty-shell files (0 bytes + 76-byte capture_started only)
        empty_zero = cap_dir / "auth_empty0.jsonl"
        empty_zero.write_bytes(b"")
        empty_shell = cap_dir / "auth_shell76.jsonl"
        empty_shell.write_text(
            '{"timestamp":"2026-12-24T00:00:00+00:00","event":"capture_started"}\n',
            encoding="utf-8",
        )

        # Six real capture files with increasing mtime
        real_files: list[Path] = []
        for i in range(6):
            p = cap_dir / f"auth_real_{i}.jsonl"
            p.write_text(
                json.dumps({"timestamp": "2026-12-24T00:00:00+00:00", "event": "response", "seq": i}) + "\n",
                encoding="utf-8",
            )
            os.utime(p, (now - 100 + i * 10, now - 100 + i * 10))
            real_files.append(p)

        stats = icloud_auth_capture.prune_capture_files(cap_dir, keep=3)
        self.assertEqual(stats["empty_removed"], 2)
        self.assertEqual(stats["rotated_removed"], 3)
        self.assertEqual(stats["total_removed"], 5)
        self.assertEqual(stats["remaining"], 3)
        self.assertFalse(empty_zero.exists())
        self.assertFalse(empty_shell.exists())
        for p in real_files[:3]:
            self.assertFalse(p.exists())
        for p in real_files[3:]:
            self.assertTrue(p.exists())


class FingerprintStoreCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._orig_db = fingerprint_store.DB_STORE_PATH
        self._orig_store = fingerprint_store.STORE_PATH
        fingerprint_store.DB_STORE_PATH = self.root / "protocol_fingerprints.db"
        fingerprint_store.STORE_PATH = self.root / "protocol_fingerprint_profiles.json"
        fingerprint_store.reset_fingerprint_cache()

    def tearDown(self) -> None:
        fingerprint_store.reset_fingerprint_cache()
        fingerprint_store.close_db_connections()
        fingerprint_store.DB_STORE_PATH = self._orig_db
        fingerprint_store.STORE_PATH = self._orig_store
        fingerprint_store.reset_fingerprint_cache()
        self._tmp.cleanup()

    def _table_counts(self) -> tuple[int, int]:
        conn = sqlite3.connect(str(fingerprint_store.DB_STORE_PATH))
        try:
            fp_cnt = int(conn.execute("SELECT COUNT(*) FROM account_fingerprints").fetchone()[0])
            st_cnt = int(conn.execute("SELECT COUNT(*) FROM account_stripe_identities").fetchone()[0])
            return fp_cnt, st_cnt
        finally:
            conn.close()

    def test_delete_account_fingerprints_cleans_both_tables_and_aliases(self) -> None:
        fingerprint_store.resolve_sticky_fingerprint("acct-keep-1", email="keep@example.com")
        fingerprint_store.resolve_sticky_fingerprint("acct-drop-1", email="drop@example.com")
        fingerprint_store.save_account_stripe_identity("email:keep@example.com", guid="g-keep", muid="m-keep")
        fingerprint_store.save_account_stripe_identity("email:drop@example.com", guid="g-drop", muid="m-drop")
        fingerprint_store.save_account_stripe_identity("acct-drop-1", guid="g-drop-a", muid="m-drop-a")

        self.assertEqual(self._table_counts(), (4, 3))

        deleted = fingerprint_store.delete_account_fingerprints(["DROP@example.com"])
        # 2 fingerprint rows (email:drop + acct-drop-1 alias) + 2 stripe rows (email:drop + acct-drop-1)
        self.assertEqual(deleted, 4)
        self.assertEqual(self._table_counts(), (2, 1))
        self.assertEqual(
            fingerprint_store.load_account_stripe_identity("email:keep@example.com").get("guid"),
            "g-keep",
        )
        self.assertEqual(fingerprint_store.load_account_stripe_identity("email:drop@example.com"), {})

    def test_prune_orphan_fingerprints_empty_valid_set_is_safe_noop(self) -> None:
        fingerprint_store.resolve_sticky_fingerprint(email="keep@example.com")
        fingerprint_store.save_account_stripe_identity("email:keep@example.com", guid="g1", muid="m1")
        self.assertEqual(self._table_counts(), (1, 1))

        self.assertEqual(fingerprint_store.prune_orphan_fingerprints(set()), 0)
        self.assertEqual(fingerprint_store.prune_orphan_fingerprints({"", "   "}), 0)
        self.assertEqual(self._table_counts(), (1, 1))

    def test_prune_orphan_fingerprints_cleans_orphans_and_keeps_valid_aliases(self) -> None:
        fingerprint_store.resolve_sticky_fingerprint("acct-live", email="live@example.com")
        fingerprint_store.resolve_sticky_fingerprint("acct-orphan", email="orphan@example.com")
        fingerprint_store.save_account_stripe_identity("email:live@example.com", guid="g-live", muid="m-live")
        fingerprint_store.save_account_stripe_identity("acct-live", guid="g-live-a", muid="m-live-a")
        fingerprint_store.save_account_stripe_identity("email:orphan@example.com", guid="g-orp", muid="m-orp")
        fingerprint_store.save_account_stripe_identity("acct-orphan", guid="g-orp-a", muid="m-orp-a")

        self.assertEqual(self._table_counts(), (4, 4))

        removed = fingerprint_store.prune_orphan_fingerprints({"live@example.com"})
        self.assertEqual(removed, 4)
        self.assertEqual(self._table_counts(), (2, 2))
        self.assertEqual(fingerprint_store.load_account_stripe_identity("acct-live").get("guid"), "g-live-a")
        self.assertEqual(fingerprint_store.load_account_stripe_identity("acct-orphan"), {})


class BackupMaintenanceRuntimeLinkageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = WorkbenchDB(self.root / "workbench.db")
        self.accounts = AccountsRepo(self.db)
        self.mgr = SQLiteBackupManager(
            self.db,
            self.root / "db_backups",
            max_keep=3,
            maintenance_hooks=build_default_maintenance_hooks(),
        )

        self._orig_fp_db = fingerprint_store.DB_STORE_PATH
        self._orig_fp_json = fingerprint_store.STORE_PATH
        fingerprint_store.DB_STORE_PATH = self.root / "protocol_fingerprints.db"
        fingerprint_store.STORE_PATH = self.root / "protocol_fingerprint_profiles.json"
        fingerprint_store.reset_fingerprint_cache()

        self.cdn_cache = rw_infra._AuthCdnStaticCache(self.root / "auth_cdn_cache", ttl_seconds=60.0)
        self.cap_dir = self.root / "artifacts" / "icloud_auth_capture"

    def tearDown(self) -> None:
        self.db.close_all()
        fingerprint_store.reset_fingerprint_cache()
        fingerprint_store.close_db_connections()
        fingerprint_store.DB_STORE_PATH = self._orig_fp_db
        fingerprint_store.STORE_PATH = self._orig_fp_json
        fingerprint_store.reset_fingerprint_cache()
        self._tmp.cleanup()

    def test_run_maintenance_links_fingerprints_cdn_cache_and_icloud_capture(self) -> None:
        self.accounts.upsert_account({"email": "live@example.com", "group": "G", "status": "ok"})
        with self.db.write_tx() as conn:
            conn.execute(
                "INSERT INTO account_sessions (email, access_token, updated_at) VALUES (?, ?, ?)",
                ("gone@example.com", "tok-orphan", "2026-01-01"),
            )

        # Seed fingerprint store with 1 live + 1 orphan account
        fingerprint_store.resolve_sticky_fingerprint(email="live@example.com")
        fingerprint_store.resolve_sticky_fingerprint(email="gone@example.com")
        fingerprint_store.save_account_stripe_identity("email:live@example.com", guid="g-l", muid="m-l")
        fingerprint_store.save_account_stripe_identity("email:gone@example.com", guid="g-g", muid="m-g")

        # Seed auth CDN cache with 1 expired + 1 live entry
        u_exp = "https://auth-cdn.oaistatic.com/assets/old.js"
        u_live = "https://auth-cdn.oaistatic.com/assets/new.js"
        self.cdn_cache.put(u_exp, "application/javascript", "*", b"old-js")
        self.cdn_cache.put(u_live, "application/javascript", "*", b"new-js")
        m_exp, _b_exp = self.cdn_cache._paths(u_exp)
        meta = json.loads(m_exp.read_text(encoding="utf-8"))
        meta["ts"] = time.time() - 7200.0
        m_exp.write_text(json.dumps(meta), encoding="utf-8")

        # Seed icloud_auth_capture with 2 empty shells + 1 real file
        self.cap_dir.mkdir(parents=True, exist_ok=True)
        (self.cap_dir / "auth_0.jsonl").write_bytes(b"")
        (self.cap_dir / "auth_shell.jsonl").write_text('{"event":"capture_started"}\n', encoding="utf-8")
        (self.cap_dir / "auth_real.jsonl").write_text('{"event":"response","status":200}\n', encoding="utf-8")

        with (
            patch.object(rw_infra, "AUTH_CDN_STATIC_CACHE", self.cdn_cache),
            patch.object(icloud_auth_capture, "DEFAULT_CAPTURE_DIR", self.cap_dir),
        ):
            report = self.mgr.run_maintenance(vacuum=False, create_safety_backup=False)

        self.assertTrue(report["ok"])
        self.assertEqual(report["orphan_sessions_deleted"], 1)
        self.assertEqual(report["orphan_fingerprints_deleted"], 2)
        self.assertEqual(report["auth_cdn_cache_pruned"], 1)
        self.assertGreater(report["auth_cdn_cache_bytes_freed"], 0)
        self.assertEqual(report["icloud_captures_pruned"], 2)
        self.assertTrue((self.cap_dir / "auth_real.jsonl").is_file())
        self.assertIsNotNone(self.cdn_cache.get(u_live))

    def test_run_maintenance_skips_fingerprint_prune_when_accounts_table_empty(self) -> None:
        fingerprint_store.resolve_sticky_fingerprint(email="existing@example.com")
        with (
            patch.object(rw_infra, "AUTH_CDN_STATIC_CACHE", self.cdn_cache),
            patch.object(icloud_auth_capture, "DEFAULT_CAPTURE_DIR", self.cap_dir),
        ):
            report = self.mgr.run_maintenance(vacuum=False, create_safety_backup=False)
        self.assertTrue(report["ok"])
        self.assertEqual(report["orphan_fingerprints_deleted"], 0)
        conn = sqlite3.connect(str(fingerprint_store.DB_STORE_PATH))
        try:
            cnt = int(conn.execute("SELECT COUNT(*) FROM account_fingerprints").fetchone()[0])
        finally:
            conn.close()
        self.assertEqual(cnt, 1)

    def test_run_maintenance_is_resilient_when_runtime_cleanup_raises(self) -> None:
        self.accounts.upsert_account({"email": "a@example.com", "group": "G", "status": "ok"})
        with (
            patch.object(fingerprint_store, "prune_orphan_fingerprints", side_effect=RuntimeError("boom-fp")),
            patch.object(self.cdn_cache, "prune_expired_and_oversized", side_effect=RuntimeError("boom-cdn")),
            patch.object(rw_infra, "AUTH_CDN_STATIC_CACHE", self.cdn_cache),
            patch.object(icloud_auth_capture, "prune_capture_files", side_effect=RuntimeError("boom-cap")),
            patch.object(icloud_auth_capture, "DEFAULT_CAPTURE_DIR", self.cap_dir),
        ):
            report = self.mgr.run_maintenance(vacuum=False, create_safety_backup=False)
        self.assertTrue(report["ok"])
        self.assertEqual(report["orphan_fingerprints_deleted"], 0)
        self.assertEqual(report["auth_cdn_cache_pruned"], 0)
        self.assertEqual(report["icloud_captures_pruned"], 0)


class FullRepoAuditRegressionTests(unittest.TestCase):
    def test_account_query_builder_time_filter_does_not_raise_name_error(self) -> None:
        from workbench.storage.account_query_builder import build_account_filter_clause

        for tf in ("24h", "7d", "30d"):
            where_sql, params, _, _ = build_account_filter_clause(time_filter=tf)
            self.assertIn("a.updated_at >= ?", where_sql)
            self.assertEqual(len(params), 1)
            self.assertIsInstance(params[0], str)
            self.assertIn("T", params[0])

    def test_hero_sms_shared_session_disables_trust_env(self) -> None:
        from adapters import hero_sms_infra

        url = "https://hero-sms.regression.invalid/api"
        sess = hero_sms_infra._get_shared_session(url)
        try:
            self.assertFalse(sess.trust_env)
        finally:
            hero_sms_infra._SHARED_SESSIONS.pop(url, None)
            sess.close()

    def test_phone_verify_409_invalid_state_stops_buying_numbers_and_recovers_inline(self) -> None:
        from types import SimpleNamespace
        from workbench.protocol import security

        class _FakeResp:
            def __init__(self, status_code: int, *, headers=None, text: str = "", json_data=None, url: str = ""):
                self.status_code = status_code
                self.headers = headers or {}
                self.text = text or (json.dumps(json_data) if json_data is not None else "")
                self._json = json_data
                self.url = url

            def json(self):
                if self._json is not None:
                    return self._json
                return json.loads(self.text) if self.text else {}

        class _FakeCookies(dict):
            def set(self, name, value, domain="", path="/"):
                self[name] = value

        sessions_created: list[int] = []
        seen_authorize_urls: list[str] = []

        class _FakeHttp:
            def __init__(self, round_idx: int):
                self.round_idx = round_idx
                self.headers = {"user-agent": "Mozilla/5.0 Chrome/146.0.0.0"}
                self.cookies = _FakeCookies()

            def get(self, url, **_kw):
                if "/codex/device" in url:
                    return _FakeResp(302, headers={"Location": "https://auth.openai.com/oauth/authorize?client_id=app_test"})
                if "/oauth/authorize" in url:
                    seen_authorize_urls.append(url)
                    if self.round_idx == 0:
                        return _FakeResp(302, headers={"Location": "https://auth.openai.com/add-phone"})
                    return _FakeResp(302, headers={"Location": "https://auth.openai.com/log-in/password"})
                if "/log-in/password" in url:
                    return _FakeResp(200, url=url)
                if "/mfa-challenge/" in url:
                    return _FakeResp(200, url=url)
                if "/add-phone" in url:
                    return _FakeResp(200, url=url)
                return _FakeResp(404, url=url)

            def post(self, url, **kw):
                if "/api/accounts/password/verify" in url:
                    return _FakeResp(200, json_data={"continue_url": "https://auth.openai.com/add-phone", "page": {"type": "add_phone"}})
                if "/api/accounts/add-phone/send" in url:
                    sent_body = json.loads(kw.get("data") or "{}")
                    if "channel" in sent_body:
                        return _FakeResp(
                            409,
                            json_data={"error": {"code": "invalid_state", "message": "channel must not be forced"}},
                        )
                    if self.round_idx == 0:
                        return _FakeResp(
                            409,
                            json_data={"error": {"code": "invalid_state", "message": "Your sign-in session is no longer valid."}},
                        )
                    return _FakeResp(200, json_data={"ok": True})
                if "/api/accounts/phone-otp/validate" in url:
                    return _FakeResp(200, json_data={"ok": True})
                return _FakeResp(404)

            def close(self):
                pass

        class _FakeProvider:
            def __init__(self):
                self.get_calls = 0
                self.cancel_calls = 0
                self.finish_calls = 0

            def get_phone_number(self, country=None):
                self.get_calls += 1
                return f"551199990000{self.get_calls}"

            def get_verification_code(self, timeout=90, stop_event=None):
                return "654321"

            def cancel(self):
                self.cancel_calls += 1

            def finish(self):
                self.finish_calls += 1

        def _fake_factory(_proxy, device_id="", fingerprint_profile=None):
            idx = len(sessions_created)
            sessions_created.append(idx)
            return _FakeHttp(idx)

        acct = SimpleNamespace(
            email="demo@icloud.com",
            openai_password="StrongPassword123!",
            openai_totp_secret="",
            auth_phone_number="",
            mail_api_url="",
        )
        prov = _FakeProvider()
        res = security.verify_phone_via_protocol(
            account=acct,
            storage_state_json=json.dumps({"cookies": [{"name": "oai-did", "value": "did-1", "domain": ".auth.openai.com", "path": "/"}]}),
            phone_provider=prov,
            max_attempts=5,
            session_factory=_fake_factory,
        )
        self.assertEqual(res["phone_status"], "verified")
        # Round 0 bought 1 number -> hit 409 invalid_state -> immediately stopped buying & cancelled (NOT 5 buys!),
        # then Round 1 ran inline auth with login_hint -> bought 1 number -> verified!
        self.assertEqual(prov.get_calls, 2)
        self.assertEqual(prov.cancel_calls, 1)
        self.assertEqual(prov.finish_calls, 1)
        self.assertTrue(any("login_hint=demo%40icloud.com" in u for u in seen_authorize_urls))


if __name__ == "__main__":
    unittest.main()
