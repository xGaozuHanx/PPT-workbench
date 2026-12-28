"""Public-edition hygiene guardrails preventing accidental leakage of private services."""
from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "artifacts",
    "data",
    "state_data",
    "dist",
    "extras",
}

FORBIDDEN_PATH_RE = re.compile(
    r"(?:team_pull|team_billing|TeamPull|teamspace|ic_veilmail|veilmail|outlook_email_api|"
    r"payment_desk|PaymentDesk|PaymentOrders|paylink_core|paylink_engine|paylink_bridge|"
    r"paylink_captcha|paylink_service|paylink_desk_service|routes_paylinks|PaylinkPage|"
    r"bin_checker|radar_hcaptcha|proxy_screener|sentinel_v5|gcash_checker|repo_orders)",
    re.IGNORECASE,
)

FORBIDDEN_CONTENT_RE = re.compile(
    r"(?:teamspace|ishenyc|ic_veilmail|veilmail|outlook_email_api|outlook_config|OutlookEmailConfig|"
    r"OutlookEmailApiReader|build_outlook_config|routes_team_pull|team_pull_billing|"
    r"TeamPullPage|TeamPullBillingPanel|D:\\RegisterMachine|"
    r"routes_paylinks|paylink_desk_service|payment_desk_stripe|payment_desk_session|"
    r"sentinel_v5_checkout|radar_hcaptcha|PaylinkPage|PaymentDeskTab|HcaptchaSettingsCard)",
    re.IGNORECASE,
)

# Exclude this guardrail test itself from content scanning.
SELF_REL = "tests/test_public_edition_guard.py"


class PublicEditionGuardTests(unittest.TestCase):
    def test_no_private_service_files_exist_in_public_edition(self) -> None:
        violations: list[str] = []
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                rel = (Path(dirpath) / name).relative_to(ROOT).as_posix()
                if rel == SELF_REL:
                    continue
                if FORBIDDEN_PATH_RE.search(rel):
                    violations.append(rel)
        self.assertEqual(
            violations,
            [],
            f"Private-only files detected in public edition: {violations}",
        )

    def test_no_private_service_references_or_local_paths_in_source(self) -> None:
        violations: list[str] = []
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                if not name.endswith((".py", ".ts", ".tsx", ".md", ".toml", ".ps1", ".cmd", ".bat", ".sh", ".json", ".cjs")):
                    continue
                if name == "package-lock.json":
                    continue
                path = Path(dirpath) / name
                rel = path.relative_to(ROOT).as_posix()
                if rel == SELF_REL:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                for lineno, line in enumerate(text.splitlines(), 1):
                    if FORBIDDEN_CONTENT_RE.search(line):
                        violations.append(f"{rel}:{lineno}: {line.strip()[:100]}")
        self.assertEqual(
            violations,
            [],
            f"Private service references or local paths leaked into public edition: {violations[:15]}",
        )


if __name__ == "__main__":
    unittest.main()
