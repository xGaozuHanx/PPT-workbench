"""Pure-Python account & session text import and email splitter services."""
from __future__ import annotations

from typing import Any

from adapters.account_io import (
    apply_access_token_account_info,
    detect_mailbox_group,
    expand_account_import_text,
    expand_session_import_text,
    parse_account_line,
    split_email_account_lines,
)
from core.app_models import MailAccount
from workbench.storage import AccountsRepo


def import_accounts_from_text(
    repo: AccountsRepo,
    text: str,
    *,
    default_group: str = "",
    protect_existing_secrets: bool = True,
) -> dict[str, Any]:
    lines = expand_account_import_text(str(text or ""))
    imported: list[MailAccount] = []
    sessions_to_save: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, str]] = []

    for idx, line in enumerate(lines, start=1):
        try:
            acct = parse_account_line(line)
            if default_group and default_group not in ("自动", "全部", ""):
                acct.group = default_group
            elif not acct.group or acct.group == "未分组":
                acct.group = detect_mailbox_group(acct.email, acct.mail_api_url)
            if isinstance(acct.imported_session, dict) and acct.imported_session:
                apply_access_token_account_info(acct, acct.imported_session)
                sessions_to_save[acct.email] = dict(acct.imported_session)
            imported.append(acct)
        except Exception as exc:
            errors.append({"line": str(idx), "preview": line[:60], "error": str(exc)[:180]})

    saved_accounts = 0
    saved_sessions = 0
    bulk_stats: dict[str, int] = {}
    if imported or sessions_to_save:
        with repo.db.write_tx():
            saved_accounts = repo.upsert_accounts_bulk(
                imported,
                protect_existing_secrets=bool(protect_existing_secrets),
                stats_out=bulk_stats,
            )
            for em, payload in sessions_to_save.items():
                repo.upsert_session(em, payload, merge=True)
                saved_sessions += 1

    return {
        "parsed_lines": len(lines),
        "imported_accounts": saved_accounts,
        "imported_sessions": saved_sessions,
        "protected_secrets_count": int(bulk_stats.get("protected_secrets_count", 0)),
        "errors": errors[:50],
    }


def import_sessions_from_text(repo: AccountsRepo, text: str) -> dict[str, Any]:
    records = expand_session_import_text(str(text or ""))
    updated = 0
    created_accounts = 0
    errors: list[str] = []

    valid_records: list[tuple[str, dict[str, Any]]] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        email = str(rec.get("email") or "").strip()
        if not email:
            errors.append("跳过一条缺少邮箱的 Session 记录")
            continue
        valid_records.append((email, rec))

    if valid_records:
        existing_emails = repo.list_all_emails_set()
        existing_targets = [em for em, _ in valid_records if em.lower() in existing_emails]
        existing_accounts = (
            repo.get_mail_accounts_by_emails(existing_targets) if existing_targets else {}
        )
        accounts_to_upsert: dict[str, MailAccount] = {}

        with repo.db.write_tx():
            for email, rec in valid_records:
                em_low = email.lower()
                acct = accounts_to_upsert.get(em_low) or existing_accounts.get(em_low)
                if acct is None:
                    acct = MailAccount(
                        email=email,
                        password="",
                        client_id="",
                        refresh_token="",
                        raw=email,
                        group=detect_mailbox_group(email, ""),
                        status="Session已导入",
                    )
                    if em_low not in existing_emails:
                        created_accounts += 1
                        existing_emails.add(em_low)
                apply_access_token_account_info(acct, rec)
                accounts_to_upsert[em_low] = acct
                repo.upsert_session(email, rec, merge=True)
                updated += 1

            if accounts_to_upsert:
                repo.upsert_accounts_bulk(list(accounts_to_upsert.values()))

    return {
        "imported_sessions": updated,
        "created_accounts": created_accounts,
        "errors": errors[:50],
    }


def split_emails_preview(text: str, *, mode: str = "dot", limit: int = 50, suffix: str = "") -> list[str]:
    raw_lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not raw_lines:
        return []
    eff_mode = str(mode or "dot").strip().lower()
    if eff_mode not in ("dot", "plus", "both"):
        eff_mode = "dot"
    eff_limit = max(1, min(1000, int(limit or 50)))
    dot_aliases = eff_mode in ("dot", "both")
    plus_aliases = eff_mode in ("plus", "both")
    plus_prefix = str(suffix or "").strip() or "oa"
    plus_count = eff_limit if plus_aliases else 0
    result, _errors = split_email_account_lines(
        raw_lines,
        dot_aliases=dot_aliases,
        plus_aliases=plus_aliases,
        plus_prefix=plus_prefix,
        plus_count=plus_count,
        max_variants_per_source=eff_limit,
    )
    return list(result)
