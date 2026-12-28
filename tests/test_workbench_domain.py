from __future__ import annotations

import builtins
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench.infra import (
    EXPORT_FORMATS,
    build_export_bundle,
    import_accounts_from_text,
    import_sessions_from_text,
)
from workbench.storage import AccountsRepo, WorkbenchDB


class WorkbenchDomainTests(unittest.TestCase):
    def test_protocol_and_infra_import_strictly_without_playwright_or_tkinter(self):
        real_import = builtins.__import__

        def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
            root = str(name or "").split(".")[0]
            if root in ("playwright", "tkinter"):
                raise ImportError(f"Blocked forbidden import in pure domain layer: {name}")
            return real_import(name, globals, locals, fromlist, level)

        # Remove cached workbench.protocol / workbench.infra / workbench.browser modules
        prefixes = ("workbench.protocol", "workbench.infra", "workbench.browser")
        saved = {k: v for k, v in sys.modules.items() if k.startswith(prefixes)}
        for k in list(saved):
            sys.modules.pop(k, None)
        try:
            with patch("builtins.__import__", side_effect=guarded_import):
                import workbench.browser  # noqa: F401
                import workbench.infra  # noqa: F401
                import workbench.protocol  # noqa: F401
        finally:
            sys.modules.update(saved)

    def test_import_and_all_export_formats_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            db = WorkbenchDB(Path(td) / "domain.db")
            repo = AccountsRepo(db)
            try:
                res = import_accounts_from_text(
                    repo,
                    "alice@icloud.com----http://127.0.0.1:8665/api/messages?to=alice@icloud.com\n"
                    "bob@outlook.com----mpw----cid----rt\n",
                )
                self.assertEqual(res["imported_accounts"], 2)
                repo.update_account_fields(
                    "alice@icloud.com",
                    openai_password="Pass123456!A",
                    openai_mfa_enabled=True,
                    openai_mfa_method="authenticator",
                    openai_totp_secret="JBSWY3DPEHPK3PXP",
                    openai_rt="rt-alice-123",
                )
                sess_res = import_sessions_from_text(
                    repo,
                    json.dumps(
                        [
                            {
                                "email": "alice@icloud.com",
                                "access_token": "tok-alice",
                                "storage_state_json": '{"cookies":[{"name":"a","value":"1"}]}',
                            }
                        ]
                    ),
                )
                self.assertEqual(sess_res["imported_sessions"], 1)
                repo.upsert_session(
                    "alice@icloud.com",
                    {
                        "paylink_url": "https://pay.openai.com/c/pay/cs_test",
                        "promo_eligible": True,
                        "v4_campaigns": ["plus-1-month-free"],
                    },
                    merge=True,
                )

                for fmt in EXPORT_FORMATS:
                    bundle = build_export_bundle(db, fmt["id"], name_prefix="test")
                    self.assertIn("filename", bundle)
                    self.assertIn("content", bundle)
                    if fmt["id"] != "legacy_state":
                        self.assertGreaterEqual(bundle["count"], 1, f"Format {fmt['id']} returned 0 rows")

                creds = build_export_bundle(db, "credentials")
                self.assertIn("alice@icloud.com----Pass123456!A----JBSWY3DPEHPK3PXP", creds["content"])
                promo = build_export_bundle(db, "promo_eligible", promo_campaign="plus-1-month-free")
                self.assertEqual(promo["content"].strip(), "alice@icloud.com")
            finally:
                db.close_all()


if __name__ == "__main__":
    unittest.main()
