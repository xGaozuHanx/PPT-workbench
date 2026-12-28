"""Tests for WAL-safe SQLite hot backup manager and FastAPI backup routes."""
from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from workbench.api.app import create_app
from workbench.api.context import WorkbenchRuntime
from workbench.storage import AccountsRepo, SQLiteBackupManager, WorkbenchDB


class TestSQLiteBackupManager(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "workbench.db"
        self.backup_dir = self.root / "db_backups"
        self.db = WorkbenchDB(self.db_path)
        self.accounts = AccountsRepo(self.db)
        self.mgr = SQLiteBackupManager(self.db, self.backup_dir, max_keep=3, auto_interval_hours=24.0)

    def tearDown(self) -> None:
        self.db.close_all()
        self._tmp.cleanup()

    def test_create_verify_and_prune_compressed_and_raw_backups(self) -> None:
        self.accounts.upsert_account({"email": "alpha@example.com", "group": "G1", "status": "ok"})
        self.accounts.upsert_session("alpha@example.com", {"access_token": "tok-1"})

        b1 = self.mgr.create_backup(label="first", compress=True)
        self.assertTrue(b1.compressed)
        self.assertTrue(b1.verified)
        self.assertEqual(b1.account_count, 1)
        self.assertEqual(b1.session_count, 1)
        self.assertTrue(Path(b1.path).is_file())

        verify1 = self.mgr.verify_backup(b1.filename)
        self.assertTrue(verify1["ok"])
        self.assertEqual(verify1["counts"]["accounts"], 1)
        self.assertEqual(verify1["counts"]["account_sessions"], 1)

        b2 = self.mgr.create_backup(label="raw", compress=False)
        self.assertFalse(b2.compressed)
        verify2 = self.mgr.verify_backup(b2.filename)
        self.assertTrue(verify2["ok"])

        # Trigger retention pruning (max_keep=3)
        b3 = self.mgr.create_backup(label="third", compress=True)
        b4 = self.mgr.create_backup(label="fourth", compress=True)
        listed = self.mgr.list_backups()
        self.assertEqual(len(listed), 3)
        self.assertIn(b4.filename, [item.filename for item in listed])
        self.assertIn(b3.filename, [item.filename for item in listed])

    def test_restore_creates_safety_backup_and_restores_state(self) -> None:
        self.accounts.upsert_account({"email": "keep@example.com", "group": "Base", "status": "ok"})
        snap = self.mgr.create_backup(label="baseline", compress=True)

        # Mutate live DB after snapshot
        self.accounts.upsert_account({"email": "extra@example.com", "group": "New", "status": "ok"})
        self.assertEqual(self.accounts.get_stats()["total"], 2)

        res = self.mgr.restore_backup(snap.filename, create_safety_backup=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["restored_from"], snap.filename)
        self.assertTrue(res["safety_backup"])
        self.assertEqual(self.accounts.get_stats()["total"], 1)
        self.assertIsNotNone(self.accounts.get_account("keep@example.com"))
        self.assertIsNone(self.accounts.get_account("extra@example.com"))

        # Database remains writable after restore
        self.accounts.upsert_account({"email": "after@example.com", "group": "Base", "status": "ok"})
        self.assertEqual(self.accounts.get_stats()["total"], 2)

    def test_path_traversal_rejected(self) -> None:
        for bad in ("../workbench.db", "..\\secret.db", "not_a_backup.db", "foo/bar.db"):
            with self.assertRaises(ValueError):
                self.mgr.resolve_backup_path(bad)

    def test_auto_backup_due_interval(self) -> None:
        self.assertTrue(self.mgr.is_auto_backup_due())
        info = self.mgr.create_backup(label="auto", compress=True)
        self.assertFalse(self.mgr.is_auto_backup_due())

        # Backdate mtime by 25 hours -> due again
        old_ts = time.time() - 25 * 3600
        os.utime(info.path, (old_ts, old_ts))
        self.assertTrue(self.mgr.is_auto_backup_due())


class TestBackupAPIRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.runtime = WorkbenchRuntime(
            db_path=self.root / "wb.db",
            auto_migrate_legacy=False,
            auto_backup=False,
        )
        self.app = create_app(self.runtime, web_dist_dir=self.root / "empty_dist")
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.runtime.close()
        self._tmp.cleanup()

    def test_backup_http_lifecycle(self) -> None:
        self.runtime.accounts.upsert_account({"email": "api@example.com", "group": "G", "status": "ok"})

        r_list0 = self.client.get("/api/backups")
        self.assertEqual(r_list0.status_code, 200)
        self.assertEqual(r_list0.json()["total_backups"], 0)

        r_create = self.client.post("/api/backups", json={"label": "ui", "compress": True})
        self.assertEqual(r_create.status_code, 200)
        fname = r_create.json()["backup"]["filename"]
        self.assertTrue(fname.endswith(".db.gz"))

        r_verify = self.client.post(f"/api/backups/{fname}/verify")
        self.assertEqual(r_verify.status_code, 200)
        self.assertTrue(r_verify.json()["ok"])
        self.assertEqual(r_verify.json()["counts"]["accounts"], 1)

        r_dl = self.client.get(f"/api/backups/{fname}/download")
        self.assertEqual(r_dl.status_code, 200)
        self.assertGreater(len(r_dl.content), 20)

        # Modify then restore via API
        self.runtime.accounts.upsert_account({"email": "temp@example.com", "group": "G", "status": "ok"})
        self.assertEqual(self.runtime.accounts.get_stats()["total"], 2)
        r_restore = self.client.post(f"/api/backups/{fname}/restore")
        self.assertEqual(r_restore.status_code, 200)
        self.assertEqual(self.runtime.accounts.get_stats()["total"], 1)

        r_del = self.client.delete(f"/api/backups/{fname}")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(r_del.json()["deleted"], fname)

        # Invalid filename rejected
        r_bad = self.client.delete("/api/backups/not_valid.db")
        self.assertEqual(r_bad.status_code, 400)


if __name__ == "__main__":
    unittest.main()
