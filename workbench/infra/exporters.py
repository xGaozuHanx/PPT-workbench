"""All account/session/credential export format builders (zero Tkinter dependencies)."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from adapters.account_io import account_export_line, build_sub2api_export
from core.app_models import MailAccount
from workbench.storage import AccountsRepo, WorkbenchDB
from workbench.storage.legacy_migrator import export_legacy_snapshot

EXPORT_FORMATS: list[dict[str, str]] = [
    {"id": "credentials", "label": "GPT 密码 / MFA (邮箱----密码----密钥)", "ext": ".txt"},
    {"id": "icloud_4part", "label": "iCloud 四段格式 (邮箱----密码----2FA----收件链接)", "ext": ".txt"},
    {"id": "at_emails", "label": "有 Access Token 的邮箱列表", "ext": ".txt"},
    {"id": "sessions", "label": "Session JSON 合集", "ext": ".json"},
    {"id": "session_with_account", "label": "Session + 账号完整合集", "ext": ".json"},
    {"id": "authorized", "label": "已授权 RT 账号", "ext": ".txt"},
    {"id": "email_rt", "label": "邮箱----RT", "ext": ".txt"},
    {"id": "sub2api", "label": "sub2api JSON", "ext": ".json"},
    {"id": "raw", "label": "原始 Raw 行", "ext": ".txt"},
    {"id": "promo_eligible", "label": "有优惠资格账号 (Plus / Team)", "ext": ".txt"},
    {"id": "legacy_state", "label": "旧版 state.json 兼容备份", "ext": ".json"},
]


_SESSION_REQUIRED_FORMATS: frozenset[str] = frozenset(
    {
        "at_emails",
        "sessions",
        "session_with_account",
        "sub2api",
        "promo_eligible",
    }
)


def build_export_bundle(
    db: WorkbenchDB,
    export_format: str,
    *,
    emails: list[str] | None = None,
    name_prefix: str = "",
    promo_campaign: str = "",
) -> dict[str, Any]:
    """Generate export text/JSON + filename + count for any supported export format."""
    repo = AccountsRepo(db)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    prefix = f"{name_prefix.strip()}_" if str(name_prefix or "").strip() else ""

    if export_format == "legacy_state":
        snap = export_legacy_snapshot(db)
        return {
            "filename": f"{prefix}state_export_{stamp}.json",
            "content_type": "application/json; charset=utf-8",
            "count": len(snap.get("accounts") or []),
            "content": json.dumps(snap, ensure_ascii=False, indent=2),
        }

    if emails:
        cleaned_emails = [str(e or "").strip() for e in emails if str(e or "").strip()]
        acct_map = repo.get_mail_accounts_by_emails(cleaned_emails)
        accounts = sorted(
            acct_map.values(),
            key=lambda a: (str(a.created_at or ""), str(a.email or "").lower()),
        )
    else:
        accounts = repo.list_all_accounts()

    sessions_lower: dict[str, dict[str, Any]] = {}
    if export_format in _SESSION_REQUIRED_FORMATS and accounts:
        if emails:
            sessions_map = repo.get_sessions_by_emails([a.email for a in accounts])
        else:
            sessions_map = repo.list_all_sessions()
        sessions_lower = {k.lower(): v for k, v in sessions_map.items()}

    def _sess(acct: MailAccount) -> dict[str, Any]:
        return sessions_lower.get(acct.email.lower(), {})

    if export_format == "credentials":
        lines = []
        for a in accounts:
            pw = str(a.openai_password or "").strip()
            sec = str(a.openai_totp_secret or "").strip()
            if pw or sec:
                lines.append(f"{a.email}----{pw}----{sec}")
        return {
            "filename": f"{prefix}gpt_credentials_{stamp}.txt",
            "content_type": "text/plain; charset=utf-8",
            "count": len(lines),
            "content": "\n".join(lines),
        }

    if export_format == "icloud_4part":
        lines = []
        for a in accounts:
            pw = str(a.openai_password or "").strip()
            sec = str(a.openai_totp_secret or "").strip()
            link = str(a.mail_api_url or "").strip()
            if pw or sec or link:
                lines.append("----".join([a.email, pw, sec, link]))
        return {
            "filename": f"{prefix}icloud_4part_{stamp}.txt",
            "content_type": "text/plain; charset=utf-8",
            "count": len(lines),
            "content": "\n".join(lines),
        }

    if export_format == "at_emails":
        lines = [a.email for a in accounts if str(_sess(a).get("access_token") or "").strip()]
        return {
            "filename": f"{prefix}at_emails_{stamp}.txt",
            "content_type": "text/plain; charset=utf-8",
            "count": len(lines),
            "content": "\n".join(lines),
        }

    if export_format == "sessions":
        items = []
        for a in accounts:
            s = _sess(a)
            if s.get("access_token") or s.get("storage_state_json"):
                items.append({"email": a.email, **s})
        return {
            "filename": f"{prefix}sessions_{stamp}.json",
            "content_type": "application/json; charset=utf-8",
            "count": len(items),
            "content": json.dumps(items, ensure_ascii=False, indent=2),
        }

    if export_format == "session_with_account":
        from adapters.account_io import account_to_dict

        items = []
        for a in accounts:
            s = _sess(a)
            if s.get("access_token") or s.get("storage_state_json"):
                items.append({"account": account_to_dict(a), "session": s})
        return {
            "filename": f"{prefix}session_with_account_{stamp}.json",
            "content_type": "application/json; charset=utf-8",
            "count": len(items),
            "content": json.dumps(items, ensure_ascii=False, indent=2),
        }

    if export_format == "authorized":
        lines = [account_export_line(a, name_prefix) for a in accounts if str(a.openai_rt or "").strip()]
        return {
            "filename": f"{prefix}authorized_{stamp}.txt",
            "content_type": "text/plain; charset=utf-8",
            "count": len(lines),
            "content": "\n".join(lines),
        }

    if export_format == "email_rt":
        lines = [f"{a.email}----{a.openai_rt}" for a in accounts if str(a.openai_rt or "").strip()]
        return {
            "filename": f"{prefix}email_rt_{stamp}.txt",
            "content_type": "text/plain; charset=utf-8",
            "count": len(lines),
            "content": "\n".join(lines),
        }

    if export_format == "sub2api":
        records = []
        for a in accounts:
            if not str(a.openai_rt or "").strip():
                continue
            s = _sess(a)
            records.append(
                {
                    "email": a.email,
                    "refresh_token": a.openai_rt,
                    "access_token": str(s.get("access_token") or ""),
                    "account_type": a.account_type,
                }
            )
        payload = build_sub2api_export(records)
        return {
            "filename": f"{prefix}sub2api_{stamp}.json",
            "content_type": "application/json; charset=utf-8",
            "count": len(records),
            "content": json.dumps(payload, ensure_ascii=False, indent=2),
        }

    if export_format == "raw":
        lines = [str(a.raw or a.email).strip() for a in accounts if str(a.raw or a.email).strip()]
        return {
            "filename": f"{prefix}raw_{stamp}.txt",
            "content_type": "text/plain; charset=utf-8",
            "count": len(lines),
            "content": "\n".join(lines),
        }

    if export_format == "promo_eligible":
        lines = []
        target_cid = str(promo_campaign or "").strip().lower()
        for a in accounts:
            s = _sess(a)
            promo = s.get("promo_json") if isinstance(s.get("promo_json"), dict) else {}
            campaigns = [str(c).lower() for c in (promo.get("v4_campaigns") or s.get("v4_campaigns") or [])]
            is_elig = bool(promo.get("promo_eligible") or s.get("promo_eligible"))
            if target_cid:
                if target_cid in campaigns or (is_elig and target_cid == "plus-1-month-free"):
                    lines.append(a.email)
            elif is_elig or campaigns:
                lines.append(a.email)
        return {
            "filename": f"{prefix}promo_{target_cid or 'all'}_{stamp}.txt",
            "content_type": "text/plain; charset=utf-8",
            "count": len(lines),
            "content": "\n".join(lines),
        }

    raise ValueError(f"不支持的导出格式: {export_format}")
