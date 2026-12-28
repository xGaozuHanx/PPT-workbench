import unittest

from core.totp_2fa import (
    build_account_password_2fa_link_lines,
    current_codes,
    generate_totp,
    normalize_totp_account_lines,
    parse_totp_account_line,
)


class Totp2FATests(unittest.TestCase):
    def test_rfc_6238_sha1_vector(self):
        code, remaining = generate_totp(
            "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
            timestamp=59,
            digits=8,
        )
        self.assertEqual(code, "94287082")
        self.assertEqual(remaining, 1)

    def test_requested_account_password_2fa_format(self):
        record = parse_totp_account_line("user@example.com-pass-word-JBSWY3DPEHPK3PXP")
        self.assertEqual(record.account, "user@example.com")
        self.assertEqual(record.password, "pass-word")
        self.assertEqual(record.saved_line(), "user@example.com-pass-word-JBSWY3DPEHPK3PXP")

    def test_pipe_and_four_dash_import_are_normalized(self):
        records = normalize_totp_account_lines(
            "a@example.com|pw|JBSWY3DPEHPK3PXP|mail\n"
            "b@example.com----pw2----JBSWY3DPEHPK3PXP"
        )
        self.assertEqual([item.account for item in records], ["a@example.com", "b@example.com"])
        self.assertTrue(all(item.saved_line().count("-") >= 2 for item in records))

    def test_current_codes_never_returns_password_or_secret(self):
        records = normalize_totp_account_lines("a@example.com-password-JBSWY3DPEHPK3PXP")
        values = current_codes(records, timestamp=60)
        self.assertEqual(values[0][0], "a@example.com")
        self.assertEqual(len(values[0][1]), 6)

    def test_build_account_password_2fa_link_lines(self):
        records = normalize_totp_account_lines(
            "User@icloud.com-password-JBSWY3DPEHPK3PXP\n"
            "missing@icloud.com-pw-JBSWY3DPEHPK3PXP"
        )

        lines, missing, duplicates = build_account_password_2fa_link_lines(
            records,
            {"user@icloud.com": "https://mail.example/messages/TOKEN/user%40icloud.com"},
        )

        self.assertEqual(
            lines,
            ["User@icloud.com----password----JBSWY3DPEHPK3PXP----https://mail.example/messages/TOKEN/user%40icloud.com"],
        )
        self.assertEqual(missing, ["missing@icloud.com"])
        self.assertEqual(duplicates, [])

    def test_four_segment_export_skips_duplicate_accounts(self):
        records = normalize_totp_account_lines(
            "a@icloud.com----pw1----JBSWY3DPEHPK3PXP\n"
            "A@icloud.com----pw2----JBSWY3DPEHPK3PXP"
        )

        lines, missing, duplicates = build_account_password_2fa_link_lines(
            records,
            {"a@icloud.com": "https://mail.example/messages/TOKEN/a"},
        )

        self.assertEqual(len(lines), 1)
        self.assertEqual(missing, [])
        self.assertEqual(duplicates, ["A@icloud.com"])


if __name__ == "__main__":
    unittest.main()
