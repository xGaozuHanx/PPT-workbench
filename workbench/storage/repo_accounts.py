"""Accounts and sessions repository backed by SQLite WAL."""
from __future__ import annotations

import threading
import time
from typing import Any, Iterable

from core.app_models import MailAccount

from .db import WorkbenchDB, now_iso
from .session_codec import (
    _AccountRecord,
    _CORE_SESSION_KEYS,
    _CaseInsensitiveEmailDict,
    _SESSION_JSON_NOISE_KEYS_LOWER,
    _SQLITE_IN_CHUNK,
    _STORAGE_STATE_NOISE_PREFIXES,
    _TEAM_ROLE_WEIGHTS,
    _account_row_to_api_summary,
    _apply_clear_fields,
    _compute_promo_eligible_flag,
    _iter_chunks,
    _json_dumps,
    _json_loads,
    _parse_int,
    _rehydrate_session_row,
    _row_to_account_record,
    _split_session_payload,
    _strip_session_noise,
    build_account_filter_clause,
    compact_session_json,
    compact_storage_state_json,
    extract_plan_expiry,
    extract_team_role,
    jwt_exp_unix,
    normalize_account_upsert_row,
    parse_iso_to_unix,
    parse_storage_state_cookies,
    row_to_mail_account,
    session_cols_to_row,
)

_STATS_CACHE_TTL_SECONDS = 5.0

_UPSERT_ACCOUNTS_OVERWRITE_SQL = """
INSERT INTO accounts (
    email, account_type, group_name, status, last_activity, raw,
    mail_password, client_id, refresh_token, mail_api_url,
    openai_password, openai_mfa_enabled, openai_mfa_method, openai_totp_secret,
    openai_rt, auth_phone_number, auth_phone_sms_url, notes, link_attempt_count,
    created_at, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(email) DO UPDATE SET
    account_type       = excluded.account_type,
    group_name         = excluded.group_name,
    status             = excluded.status,
    last_activity      = excluded.last_activity,
    raw                = CASE WHEN excluded.raw != '' THEN excluded.raw ELSE accounts.raw END,
    mail_password      = CASE WHEN excluded.mail_password != '' THEN excluded.mail_password ELSE accounts.mail_password END,
    client_id          = CASE WHEN excluded.client_id != '' THEN excluded.client_id ELSE accounts.client_id END,
    refresh_token      = CASE WHEN excluded.refresh_token != '' THEN excluded.refresh_token ELSE accounts.refresh_token END,
    mail_api_url       = CASE WHEN excluded.mail_api_url != '' THEN excluded.mail_api_url ELSE accounts.mail_api_url END,
    openai_password    = CASE WHEN excluded.openai_password != '' THEN excluded.openai_password ELSE accounts.openai_password END,
    openai_mfa_enabled = CASE WHEN excluded.openai_mfa_enabled = 1 THEN 1 ELSE accounts.openai_mfa_enabled END,
    openai_mfa_method  = CASE WHEN excluded.openai_mfa_method != '' THEN excluded.openai_mfa_method ELSE accounts.openai_mfa_method END,
    openai_totp_secret = CASE WHEN excluded.openai_totp_secret != '' THEN excluded.openai_totp_secret ELSE accounts.openai_totp_secret END,
    openai_rt          = CASE WHEN excluded.openai_rt != '' THEN excluded.openai_rt ELSE accounts.openai_rt END,
    auth_phone_number  = CASE WHEN excluded.auth_phone_number != '' THEN excluded.auth_phone_number ELSE accounts.auth_phone_number END,
    auth_phone_sms_url = CASE WHEN excluded.auth_phone_sms_url != '' THEN excluded.auth_phone_sms_url ELSE accounts.auth_phone_sms_url END,
    notes              = CASE WHEN excluded.notes != '' THEN excluded.notes ELSE accounts.notes END,
    link_attempt_count = MAX(accounts.link_attempt_count, excluded.link_attempt_count),
    updated_at         = excluded.updated_at
"""

_UPSERT_ACCOUNTS_PROTECT_SECRETS_SQL = """
INSERT INTO accounts (
    email, account_type, group_name, status, last_activity, raw,
    mail_password, client_id, refresh_token, mail_api_url,
    openai_password, openai_mfa_enabled, openai_mfa_method, openai_totp_secret,
    openai_rt, auth_phone_number, auth_phone_sms_url, notes, link_attempt_count,
    created_at, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(email) DO UPDATE SET
    account_type       = excluded.account_type,
    group_name         = excluded.group_name,
    status             = excluded.status,
    last_activity      = excluded.last_activity,
    raw                = CASE WHEN excluded.raw != '' THEN excluded.raw ELSE accounts.raw END,
    mail_password      = CASE WHEN excluded.mail_password != '' THEN excluded.mail_password ELSE accounts.mail_password END,
    client_id          = CASE WHEN excluded.client_id != '' THEN excluded.client_id ELSE accounts.client_id END,
    refresh_token      = CASE WHEN excluded.refresh_token != '' THEN excluded.refresh_token ELSE accounts.refresh_token END,
    mail_api_url       = CASE WHEN excluded.mail_api_url != '' THEN excluded.mail_api_url ELSE accounts.mail_api_url END,
    openai_password    = CASE WHEN accounts.openai_password != '' THEN accounts.openai_password ELSE excluded.openai_password END,
    openai_mfa_enabled = MAX(accounts.openai_mfa_enabled, excluded.openai_mfa_enabled),
    openai_mfa_method  = CASE WHEN accounts.openai_mfa_method != '' THEN accounts.openai_mfa_method ELSE excluded.openai_mfa_method END,
    openai_totp_secret = CASE WHEN accounts.openai_totp_secret != '' THEN accounts.openai_totp_secret ELSE excluded.openai_totp_secret END,
    openai_rt          = CASE WHEN accounts.openai_rt != '' THEN accounts.openai_rt ELSE excluded.openai_rt END,
    auth_phone_number  = CASE WHEN excluded.auth_phone_number != '' THEN excluded.auth_phone_number ELSE accounts.auth_phone_number END,
    auth_phone_sms_url = CASE WHEN excluded.auth_phone_sms_url != '' THEN excluded.auth_phone_sms_url ELSE accounts.auth_phone_sms_url END,
    notes              = CASE WHEN excluded.notes != '' THEN excluded.notes ELSE accounts.notes END,
    link_attempt_count = MAX(accounts.link_attempt_count, excluded.link_attempt_count),
    updated_at         = excluded.updated_at
"""

_UPSERT_SESSION_SQL = """
INSERT INTO account_sessions (
    email, access_token, token_exp, openai_created_ts, plan_exp, plan_expires_at,
    session_json, storage_state_json,
    liveness_status, iq_status, iq_difficulty, iq_json, quota_json,
    promo_json, trial_json, paylink_url, paylink_mode,
    promo_eligible, has_session, team_role,
    extra_json, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(email) DO UPDATE SET
    access_token       = excluded.access_token,
    token_exp          = excluded.token_exp,
    openai_created_ts  = CASE WHEN excluded.openai_created_ts > 0 THEN excluded.openai_created_ts ELSE account_sessions.openai_created_ts END,
    plan_exp           = excluded.plan_exp,
    plan_expires_at    = excluded.plan_expires_at,
    session_json       = excluded.session_json,
    storage_state_json = excluded.storage_state_json,
    liveness_status    = excluded.liveness_status,
    iq_status          = excluded.iq_status,
    iq_difficulty      = excluded.iq_difficulty,
    iq_json            = excluded.iq_json,
    quota_json         = excluded.quota_json,
    promo_json         = excluded.promo_json,
    trial_json         = excluded.trial_json,
    paylink_url        = excluded.paylink_url,
    paylink_mode       = excluded.paylink_mode,
    promo_eligible     = excluded.promo_eligible,
    has_session        = excluded.has_session,
    team_role          = excluded.team_role,
    extra_json         = excluded.extra_json,
    updated_at         = excluded.updated_at
"""


class AccountsRepo:
    def __init__(self, db: WorkbenchDB) -> None:
        self.db = db
        self._cache_lock = threading.Lock()
        self._stats_cache: tuple[int, float, dict[str, int]] | None = None
        self._groups_cache: tuple[int, list[dict[str, Any]]] | None = None
        self.last_protected_secrets_count: int = 0

    def invalidate_caches(self) -> None:
        with self._cache_lock:
            self._stats_cache = None
            self._groups_cache = None

    def upsert_account(
        self,
        account: MailAccount | dict[str, Any],
        *,
        link_attempt_count: int | None = None,
        protect_existing_secrets: bool = False,
    ) -> None:
        self.upsert_accounts_bulk(
            [account],
            link_attempt_counts=(
                {
                    str(
                        getattr(account, "email", "")
                        or (account.get("email") if isinstance(account, dict) else "")
                    ).lower(): link_attempt_count
                }
                if link_attempt_count is not None
                else None
            ),
            protect_existing_secrets=protect_existing_secrets,
        )

    def upsert_accounts_bulk(
        self,
        accounts: list[MailAccount | dict[str, Any]],
        *,
        link_attempt_counts: dict[str, int] | None = None,
        protect_existing_secrets: bool = False,
        stats_out: dict[str, int] | None = None,
    ) -> int:
        if not accounts:
            self.last_protected_secrets_count = 0
            if stats_out is not None:
                stats_out["protected_secrets_count"] = 0
            return 0
        counts = {str(k or "").strip().lower(): int(v or 0) for k, v in (link_attempt_counts or {}).items()}
        ts = now_iso()
        rows: list[tuple[Any, ...]] = []
        for item in accounts:
            row = normalize_account_upsert_row(item, counts, ts)
            if row is not None:
                rows.append(row)
        if not rows:
            self.last_protected_secrets_count = 0
            if stats_out is not None:
                stats_out["protected_secrets_count"] = 0
            return 0

        protected_count = 0
        with self.db.write_tx() as conn:
            if protect_existing_secrets:
                unique_emails = list(dict.fromkeys(str(r[0]) for r in rows))
                existing_secrets: dict[str, list[str]] = {}
                for chunk in _iter_chunks(unique_emails, _SQLITE_IN_CHUNK):
                    placeholders = ",".join("?" for _ in chunk)
                    found = conn.execute(
                        f"SELECT email, openai_password, openai_totp_secret, openai_rt "
                        f"FROM accounts WHERE email IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    for rec in found:
                        existing_secrets[str(rec["email"]).lower()] = [
                            str(rec["openai_password"] or ""),
                            str(rec["openai_totp_secret"] or ""),
                            str(rec["openai_rt"] or ""),
                        ]
                protected_emails: set[str] = set()
                # Row indices: 0=email, 10=openai_password, 13=openai_totp_secret, 14=openai_rt
                for r in rows:
                    em_low = str(r[0]).lower()
                    incoming = (str(r[10] or ""), str(r[13] or ""), str(r[14] or ""))
                    cur = existing_secrets.get(em_low)
                    if cur is None:
                        existing_secrets[em_low] = [incoming[0], incoming[1], incoming[2]]
                        continue
                    for idx in range(3):
                        if cur[idx] and incoming[idx] and incoming[idx] != cur[idx]:
                            protected_emails.add(em_low)
                        elif not cur[idx] and incoming[idx]:
                            cur[idx] = incoming[idx]
                protected_count = len(protected_emails)
                conn.executemany(_UPSERT_ACCOUNTS_PROTECT_SECRETS_SQL, rows)
            else:
                conn.executemany(_UPSERT_ACCOUNTS_OVERWRITE_SQL, rows)

        self.last_protected_secrets_count = protected_count
        if stats_out is not None:
            stats_out["protected_secrets_count"] = protected_count
        return len(rows)

    def get_account(self, email: str) -> MailAccount | None:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE email = ?", (str(email or "").strip(),)).fetchone()
            return row_to_mail_account(row) if row else None

    def get_accounts_by_emails(self, emails: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Batch-fetch account dicts by email (chunked by 500, case-insensitive lookup)."""
        cleaned = list(dict.fromkeys(str(e or "").strip() for e in (emails or ()) if str(e or "").strip()))
        out: _CaseInsensitiveEmailDict = _CaseInsensitiveEmailDict()
        if not cleaned:
            return out
        with self.db.read() as conn:
            for chunk in _iter_chunks(cleaned, _SQLITE_IN_CHUNK):
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT * FROM accounts WHERE email IN ({placeholders})",
                    chunk,
                ).fetchall()
                for row in rows:
                    rec = _row_to_account_record(row)
                    out[rec["email"].lower()] = rec
        return out

    def get_mail_accounts_by_emails(self, emails: Iterable[str]) -> dict[str, MailAccount]:
        """Batch-fetch MailAccount objects by email (chunked by 500, ordered by created_at ASC, email ASC)."""
        cleaned = list(dict.fromkeys(str(e or "").strip() for e in (emails or ()) if str(e or "").strip()))
        out: _CaseInsensitiveEmailDict = _CaseInsensitiveEmailDict()
        if not cleaned:
            return out
        with self.db.read() as conn:
            for chunk in _iter_chunks(cleaned, _SQLITE_IN_CHUNK):
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT * FROM accounts WHERE email IN ({placeholders}) ORDER BY created_at ASC, email ASC",
                    chunk,
                ).fetchall()
                for row in rows:
                    acct = row_to_mail_account(row)
                    out[acct.email.lower()] = acct
        return out

    def get_sessions_by_emails(self, emails: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Batch-fetch rehydrated session dicts by email (chunked by 500, case-insensitive lookup)."""
        cleaned = list(dict.fromkeys(str(e or "").strip() for e in (emails or ()) if str(e or "").strip()))
        out: _CaseInsensitiveEmailDict = _CaseInsensitiveEmailDict()
        if not cleaned:
            return out
        with self.db.read() as conn:
            for chunk in _iter_chunks(cleaned, _SQLITE_IN_CHUNK):
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT * FROM account_sessions WHERE email IN ({placeholders})",
                    chunk,
                ).fetchall()
                for row in rows:
                    em = str(row["email"] or "").strip()
                    if em:
                        out[em.lower()] = _rehydrate_session_row(row)
        return out

    def list_all_emails_set(self) -> set[str]:
        """Return a lowercase set of all account emails for O(1) deduplication."""
        with self.db.read() as conn:
            rows = conn.execute("SELECT email FROM accounts").fetchall()
            return {str(r["email"] or "").strip().lower() for r in rows if str(r["email"] or "").strip()}

    def get_account_detail(self, email: str, *, include_secrets: bool = False) -> dict[str, Any] | None:
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT a.*,
                       s.access_token, s.token_exp, s.openai_created_ts, s.plan_exp, s.plan_expires_at,
                       s.session_json, s.storage_state_json,
                       s.liveness_status, s.iq_status, s.iq_difficulty, s.iq_json, s.quota_json,
                       s.promo_json, s.trial_json,
                       s.paylink_url, s.paylink_mode, s.promo_eligible, s.has_session, s.team_role,
                       s.extra_json,
                       s.updated_at AS session_updated_at
                FROM accounts a
                LEFT JOIN account_sessions s ON a.email = s.email
                WHERE a.email = ?
                """,
                (str(email or "").strip(),),
            ).fetchone()
        if not row:
            return None
        summary = _account_row_to_api_summary(row)
        summary["session_updated_at"] = str(row["session_updated_at"] or "")
        summary["has_session_json"] = bool(str(row["session_json"] or "").strip())
        summary["has_storage_state"] = bool(str(row["storage_state_json"] or "").strip())
        summary["iq"] = _json_loads(row["iq_json"], {}) if "iq_json" in row.keys() else {}
        summary["promo"] = _json_loads(row["promo_json"], {})
        summary["trial"] = _json_loads(row["trial_json"], {})
        extra = _json_loads(row["extra_json"], {})
        summary["account_info"] = extra.get("account_info") if isinstance(extra.get("account_info"), dict) else {}
        if include_secrets:
            summary["openai_password"] = str(row["openai_password"] or "")
            summary["openai_totp_secret"] = str(row["openai_totp_secret"] or "")
            summary["openai_rt"] = str(row["openai_rt"] or "")
            summary["mail_api_url"] = str(row["mail_api_url"] or "")
            summary["raw"] = str(row["raw"] or "")
            summary["access_token"] = str(row["access_token"] or "")
            summary["session_json"] = str(row["session_json"] or "")
            summary["storage_state_json"] = str(row["storage_state_json"] or "")
        return summary

    def update_account_fields(self, email: str, **fields: Any) -> bool:
        allowed = {
            "account_type": "account_type",
            "group": "group_name",
            "group_name": "group_name",
            "status": "status",
            "last_activity": "last_activity",
            "raw": "raw",
            "mail_password": "mail_password",
            "client_id": "client_id",
            "refresh_token": "refresh_token",
            "mail_api_url": "mail_api_url",
            "openai_password": "openai_password",
            "openai_mfa_enabled": "openai_mfa_enabled",
            "openai_mfa_method": "openai_mfa_method",
            "openai_totp_secret": "openai_totp_secret",
            "openai_rt": "openai_rt",
            "auth_phone_number": "auth_phone_number",
            "auth_phone_sms_url": "auth_phone_sms_url",
            "notes": "notes",
            "link_attempt_count": "link_attempt_count",
        }
        sets: list[str] = []
        params: list[Any] = []
        for k, v in fields.items():
            col = allowed.get(k)
            if not col:
                continue
            if col == "openai_mfa_enabled":
                v = 1 if v else 0
            sets.append(f"{col} = ?")
            params.append(v)
        if not sets:
            return False
        sets.append("updated_at = ?")
        params.append(now_iso())
        params.append(str(email or "").strip())
        with self.db.write_tx() as conn:
            cur = conn.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE email = ?", params)
            return cur.rowcount > 0

    def increment_link_attempt(self, email: str) -> int:
        ts = now_iso()
        em = str(email or "").strip()
        with self.db.write_tx() as conn:
            conn.execute(
                "UPDATE accounts SET link_attempt_count = link_attempt_count + 1, updated_at = ? WHERE email = ?",
                (ts, em),
            )
            row = conn.execute("SELECT link_attempt_count FROM accounts WHERE email = ?", (em,)).fetchone()
            return int(row["link_attempt_count"]) if row else 0

    def rename_account_email(
        self,
        old_email: str,
        new_email: str,
        *,
        status: str = "",
        last_activity: str = "",
    ) -> bool:
        old_em = str(old_email or "").strip()
        new_em = str(new_email or "").strip()
        if not old_em or not new_em:
            return False
        ts = now_iso()
        with self.db.write_tx() as conn:
            existing_old = conn.execute("SELECT 1 FROM accounts WHERE email = ?", (old_em,)).fetchone()
            if not existing_old:
                return False
            if old_em.lower() != new_em.lower():
                conn.execute("DELETE FROM accounts WHERE email = ?", (new_em,))
                conn.execute("DELETE FROM account_sessions WHERE email = ?", (new_em,))
            sets = ["email = ?", "updated_at = ?"]
            params: list[Any] = [new_em, ts]
            if status:
                sets.append("status = ?")
                params.append(status)
            if last_activity:
                sets.append("last_activity = ?")
                params.append(last_activity)
            params.append(old_em)
            conn.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE email = ?", params)
            conn.execute(
                "UPDATE account_sessions SET email = ?, updated_at = ? WHERE email = ?",
                (new_em, ts, old_em),
            )
            return True

    def delete_accounts(self, emails: list[str], *, delete_sessions: bool = True) -> int:
        cleaned = list(dict.fromkeys(str(e or "").strip() for e in emails if str(e or "").strip()))
        if not cleaned:
            return 0
        deleted_total = 0
        with self.db.write_tx() as conn:
            for chunk in _iter_chunks(cleaned, _SQLITE_IN_CHUNK):
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(f"DELETE FROM accounts WHERE email IN ({placeholders})", chunk)
                deleted_total += int(cur.rowcount or 0)
                if delete_sessions:
                    conn.execute(f"DELETE FROM account_sessions WHERE email IN ({placeholders})", chunk)
        return deleted_total

    def set_group_bulk(self, emails: list[str], group_name: str) -> int:
        cleaned = list(dict.fromkeys(str(e or "").strip() for e in emails if str(e or "").strip()))
        if not cleaned:
            return 0
        grp = str(group_name or "未分组").strip() or "未分组"
        ts = now_iso()
        updated_total = 0
        with self.db.write_tx() as conn:
            for chunk in _iter_chunks(cleaned, _SQLITE_IN_CHUNK):
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"UPDATE accounts SET group_name = ?, updated_at = ? WHERE email IN ({placeholders})",
                    [grp, ts, *chunk],
                )
                updated_total += int(cur.rowcount or 0)
        return updated_total

    def set_notes_bulk(self, emails: list[str], notes: str, *, append: bool = False) -> int:
        cleaned = list(dict.fromkeys(str(e or "").strip() for e in emails if str(e or "").strip()))
        if not cleaned:
            return 0
        text = str(notes or "").strip()[:500]
        ts = now_iso()
        updated_total = 0
        with self.db.write_tx() as conn:
            for chunk in _iter_chunks(cleaned, _SQLITE_IN_CHUNK):
                placeholders = ",".join("?" for _ in chunk)
                if append and text:
                    cur = conn.execute(
                        f"""
                        UPDATE accounts
                        SET notes = CASE
                            WHEN COALESCE(notes, '') = '' THEN ?
                            ELSE substr(notes || ' | ' || ?, 1, 500)
                        END,
                        updated_at = ?
                        WHERE email IN ({placeholders})
                        """,
                        [text, text, ts, *chunk],
                    )
                else:
                    cur = conn.execute(
                        f"UPDATE accounts SET notes = ?, updated_at = ? WHERE email IN ({placeholders})",
                        [text, ts, *chunk],
                    )
                updated_total += int(cur.rowcount or 0)
        return updated_total

    def upsert_session(
        self,
        email: str,
        data: dict[str, Any],
        *,
        merge: bool = True,
        clear_fields: Iterable[str] = (),
        paylink_url_fallback: str = "",
    ) -> dict[str, Any]:
        """Atomically read-merge-clear-compact-write a session inside a single write_tx() (TOCTOU-safe)."""
        em = str(email or "").strip()
        if not em:
            return {}
        incoming = dict(data or {})
        incoming_at = str(incoming.get("access_token") or incoming.get("accessToken") or "").strip()
        if incoming_at and not str(incoming.get("access_token") or "").strip():
            incoming["access_token"] = incoming_at
        clear_list = [str(f or "").strip() for f in (clear_fields or ()) if str(f or "").strip()]
        ts = now_iso()

        with self.db.write_tx() as conn:
            merged_payload = dict(incoming)
            if merge:
                row = conn.execute("SELECT * FROM account_sessions WHERE email = ?", (em,)).fetchone()
                if row is not None:
                    existing = _rehydrate_session_row(row)
                    combined = dict(existing)
                    old_at = str(existing.get("access_token") or "").strip()
                    if incoming_at and incoming_at != old_at and not _parse_int(incoming.get("token_exp")):
                        combined.pop("token_exp", None)
                    if ("v4_workspaces" in merged_payload or "team_workspaces" in merged_payload) and (
                        "plan_exp" not in merged_payload and "plan_expires_at" not in merged_payload
                    ):
                        combined.pop("plan_exp", None)
                        combined.pop("plan_expires_at", None)
                    for k, v in merged_payload.items():
                        if k == "team_role" and v == "":
                            combined[k] = ""
                        elif v is not None and v != "":
                            combined[k] = v
                    merged_payload = combined
            if clear_list:
                _apply_clear_fields(merged_payload, clear_list)
            cols = _split_session_payload(merged_payload, paylink_url_fallback=paylink_url_fallback)
            merged_payload["access_token"] = cols["access_token"]
            merged_payload["token_exp"] = cols["token_exp"]
            merged_payload["plan_exp"] = cols["plan_exp"]
            merged_payload["plan_expires_at"] = cols["plan_expires_at"]
            merged_payload["session_json"] = cols["session_json"]
            merged_payload["storage_state_json"] = cols["storage_state_json"]
            conn.execute(_UPSERT_SESSION_SQL, session_cols_to_row(em, cols, ts))
        return merged_payload

    def upsert_sessions_bulk(
        self,
        sessions: dict[str, dict[str, Any]],
        *,
        results_urls: dict[str, str] | None = None,
    ) -> int:
        if not sessions:
            return 0
        url_map = {str(k or "").strip().lower(): str(v or "") for k, v in (results_urls or {}).items()}
        ts = now_iso()
        rows: list[tuple[Any, ...]] = []
        for email, payload in sessions.items():
            em = str(email or "").strip()
            if not em or not isinstance(payload, dict):
                continue
            cols = _split_session_payload(payload, paylink_url_fallback=url_map.get(em.lower(), ""))
            rows.append(session_cols_to_row(em, cols, ts))
        if not rows:
            return 0
        with self.db.write_tx() as conn:
            conn.executemany(_UPSERT_SESSION_SQL, rows)
        return len(rows)

    def compact_existing_sessions(self, *, batch_size: int = 200) -> dict[str, int]:
        """Idempotently compact historical session_json and storage_state_json rows in place."""
        step = max(20, min(1000, int(batch_size or 200)))
        scanned = 0
        compacted = 0
        bytes_saved = 0
        last_rowid = 0
        while True:
            with self.db.read() as conn:
                rows = conn.execute(
                    """
                    SELECT rowid, email, access_token, session_json, storage_state_json, promo_json, trial_json,
                           has_session, promo_eligible, updated_at
                    FROM account_sessions
                    WHERE rowid > ?
                    ORDER BY rowid ASC
                    LIMIT ?
                    """,
                    (last_rowid, step),
                ).fetchall()
            if not rows:
                break
            updates: list[tuple[str, str, int, int, str, str, int]] = []
            for row in rows:
                last_rowid = int(row["rowid"])
                scanned += 1
                old_sj = str(row["session_json"] or "")
                old_ss = str(row["storage_state_json"] or "")
                new_sj = compact_session_json(old_sj) if old_sj else ""
                new_ss = compact_storage_state_json(old_ss) if old_ss else ""
                has_sess = 1 if (str(row["access_token"] or "").strip() or new_ss.strip()) else 0
                promo_obj = _json_loads(row["promo_json"], {})
                trial_obj = _json_loads(row["trial_json"], {})
                promo_flag = _compute_promo_eligible_flag(promo_obj, trial_obj)
                if (
                    new_sj != old_sj
                    or new_ss != old_ss
                    or int(row["has_session"] or 0) != has_sess
                    or int(row["promo_eligible"] or 0) != promo_flag
                ):
                    saved = max(0, len(old_sj.encode("utf-8")) - len(new_sj.encode("utf-8"))) + max(
                        0, len(old_ss.encode("utf-8")) - len(new_ss.encode("utf-8"))
                    )
                    updates.append((new_sj, new_ss, has_sess, promo_flag, str(row["email"]), str(row["updated_at"] or ""), saved))
            if updates:
                with self.db.write_tx() as conn:
                    for new_sj, new_ss, has_sess, promo_flag, em, expected_updated_at, saved in updates:
                        cur = conn.execute(
                            """
                            UPDATE account_sessions
                            SET session_json = ?, storage_state_json = ?, has_session = ?, promo_eligible = ?
                            WHERE email = ? AND COALESCE(updated_at, '') = ?
                            """,
                            (new_sj, new_ss, has_sess, promo_flag, em, expected_updated_at),
                        )
                        if int(cur.rowcount or 0) == 1:
                            compacted += 1
                            bytes_saved += saved
        return {
            "scanned": scanned,
            "compacted": compacted,
            "bytes_saved": bytes_saved,
        }

    def get_session(self, email: str) -> dict[str, Any] | None:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT * FROM account_sessions WHERE email = ?",
                (str(email or "").strip(),),
            ).fetchone()
            return _rehydrate_session_row(row) if row else None

    def reconcile_token_exps(self) -> int:
        """Sync account_sessions.token_exp from stored access_token JWT exp where mismatched."""
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT email, access_token, token_exp FROM account_sessions WHERE COALESCE(access_token, '') != ''"
            ).fetchall()
        updates: list[tuple[int, str]] = []
        for row in rows:
            jwt_exp = jwt_exp_unix(str(row["access_token"] or ""))
            if jwt_exp > 0 and jwt_exp != _parse_int(row["token_exp"]):
                updates.append((jwt_exp, str(row["email"])))
        if not updates:
            return 0
        with self.db.write_tx() as conn:
            conn.executemany("UPDATE account_sessions SET token_exp = ? WHERE email = ?", updates)
        return len(updates)

    def reconcile_plan_exps(self) -> int:
        """Backfill account_sessions.plan_exp / plan_expires_at from stored promo_json workspaces."""
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT s.email, s.promo_json, s.plan_exp, s.plan_expires_at,
                       COALESCE(a.account_type, '') AS account_type
                FROM account_sessions s
                LEFT JOIN accounts a ON a.email = s.email
                WHERE COALESCE(s.promo_json, '') != '' AND COALESCE(s.promo_json, '{}') != '{}'
                """
            ).fetchall()
        updates: list[tuple[int, str, str]] = []
        for row in rows:
            promo = _json_loads(row["promo_json"], {})
            if not promo:
                continue
            exp_ts, iso_str = extract_plan_expiry(promo, account_type=str(row["account_type"] or ""))
            if exp_ts > 0 and (exp_ts != _parse_int(row["plan_exp"]) or iso_str != str(row["plan_expires_at"] or "")):
                updates.append((exp_ts, iso_str, str(row["email"])))
        if not updates:
            return 0
        with self.db.write_tx() as conn:
            conn.executemany(
                "UPDATE account_sessions SET plan_exp = ?, plan_expires_at = ? WHERE email = ?",
                updates,
            )
        return len(updates)

    def list_groups(self) -> list[dict[str, Any]]:
        ver = self.db.write_version
        with self._cache_lock:
            if self._groups_cache is not None and self._groups_cache[0] == ver:
                return [dict(item) for item in self._groups_cache[1]]
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT group_name, COUNT(*) AS cnt FROM accounts GROUP BY group_name ORDER BY cnt DESC, group_name ASC"
            ).fetchall()
        result = [{"name": str(r["group_name"]), "count": int(r["cnt"])} for r in rows]
        if self.db.write_version == ver:
            with self._cache_lock:
                self._groups_cache = (ver, result)
        return [dict(item) for item in result]

    def get_stats(self) -> dict[str, int]:
        ver = self.db.write_version
        now_mono = time.monotonic()
        with self._cache_lock:
            if (
                self._stats_cache is not None
                and self._stats_cache[0] == ver
                and self._stats_cache[1] > now_mono
            ):
                return dict(self._stats_cache[2])

        now_ts = int(time.time())
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN COALESCE(s.has_session, 0) = 1 THEN 1 ELSE 0 END) AS with_session,
                    SUM(CASE WHEN COALESCE(s.access_token, '') != '' AND (COALESCE(s.token_exp, 0) = 0 OR s.token_exp > ?) THEN 1 ELSE 0 END) AS token_valid,
                    SUM(CASE WHEN a.openai_mfa_enabled = 1 OR COALESCE(a.openai_totp_secret, '') != '' THEN 1 ELSE 0 END) AS with_mfa,
                    SUM(CASE WHEN COALESCE(a.openai_rt, '') != '' THEN 1 ELSE 0 END) AS with_rt,
                    SUM(CASE WHEN COALESCE(a.auth_phone_number, '') != '' THEN 1 ELSE 0 END) AS with_phone,
                    SUM(CASE WHEN COALESCE(s.liveness_status, '') IN ('alive', 'available', '正常') THEN 1 ELSE 0 END) AS alive,
                    SUM(CASE WHEN COALESCE(s.iq_status, '') = 'high' THEN 1 ELSE 0 END) AS iq_high,
                    SUM(CASE WHEN COALESCE(s.iq_status, '') = 'degraded' THEN 1 ELSE 0 END) AS iq_degraded,
                    SUM(CASE WHEN COALESCE(s.promo_eligible, 0) = 1 THEN 1 ELSE 0 END) AS trial_eligible,
                    SUM(CASE WHEN COALESCE(s.paylink_url, '') != '' THEN 1 ELSE 0 END) AS with_link,
                    SUM(CASE WHEN a.account_type = 'team' COLLATE NOCASE THEN 1 ELSE 0 END) AS team_accounts,
                    SUM(CASE WHEN COALESCE(s.team_role, '') IN ('primary_owner', 'co_owner', 'owner') THEN 1 ELSE 0 END) AS team_owners,
                    SUM(CASE WHEN COALESCE(s.team_role, '') = 'primary_owner' THEN 1 ELSE 0 END) AS team_primary_owners,
                    SUM(CASE WHEN a.account_type COLLATE NOCASE IN ('plus', 'pro') THEN 1 ELSE 0 END) AS plus_accounts,
                    SUM(CASE WHEN COALESCE(s.plan_exp, 0) > ? AND COALESCE(s.plan_exp, 0) <= ? THEN 1 ELSE 0 END) AS expiring_soon,
                    SUM(CASE WHEN COALESCE(s.plan_exp, 0) > 0 AND COALESCE(s.plan_exp, 0) <= ? THEN 1 ELSE 0 END) AS plan_expired
                FROM accounts a
                LEFT JOIN account_sessions s ON a.email = s.email
                """,
                (now_ts + 60, now_ts, now_ts + 7 * 86400, now_ts),
            ).fetchone()
        stats = {k: int(row[k] or 0) for k in row.keys()} if row else {}
        if self.db.write_version == ver:
            with self._cache_lock:
                self._stats_cache = (ver, time.monotonic() + _STATS_CACHE_TTL_SECONDS, stats)
        return dict(stats)

    def _build_filter_clause(self, **kwargs: Any) -> tuple[str, list[Any], str, str]:
        return build_account_filter_clause(**kwargs)

    def list_matching_emails(
        self,
        *,
        group: str = "",
        account_type: str = "",
        stage: str = "",
        rt_filter: str = "",
        mfa_filter: str = "",
        phone_filter: str = "",
        iq_filter: str = "",
        promo_filter: str = "",
        time_filter: str = "",
        search: str = "",
        sort_by: str = "updated_at",
        sort_dir: str = "desc",
        limit: int = 10000,
    ) -> dict[str, Any]:
        where_sql, params, order_expr, _order_dir = self._build_filter_clause(
            group=group,
            account_type=account_type,
            stage=stage,
            rt_filter=rt_filter,
            mfa_filter=mfa_filter,
            phone_filter=phone_filter,
            iq_filter=iq_filter,
            promo_filter=promo_filter,
            time_filter=time_filter,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
        )
        cap = max(1, min(20000, int(limit or 10000)))
        with self.db.read() as conn:
            rows = conn.execute(
                f"""
                SELECT a.email
                FROM accounts a
                LEFT JOIN account_sessions s ON a.email = s.email
                {where_sql}
                ORDER BY {order_expr}, a.email ASC
                LIMIT ?
                """,
                [*params, cap],
            ).fetchall()
        emails = [str(r["email"]) for r in rows]
        return {"emails": emails, "total": len(emails)}

    def query_accounts(
        self,
        *,
        group: str = "",
        account_type: str = "",
        stage: str = "",
        rt_filter: str = "",
        mfa_filter: str = "",
        phone_filter: str = "",
        iq_filter: str = "",
        promo_filter: str = "",
        time_filter: str = "",
        search: str = "",
        sort_by: str = "updated_at",
        sort_dir: str = "desc",
        page: int = 1,
        page_size: int = 100,
    ) -> dict[str, Any]:
        where_sql, params, order_expr, _order_dir = self._build_filter_clause(
            group=group,
            account_type=account_type,
            stage=stage,
            rt_filter=rt_filter,
            mfa_filter=mfa_filter,
            phone_filter=phone_filter,
            iq_filter=iq_filter,
            promo_filter=promo_filter,
            time_filter=time_filter,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
        )

        page = max(1, int(page or 1))
        page_size = max(1, min(1000, int(page_size or 100)))
        offset = (page - 1) * page_size

        with self.db.read() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM accounts a LEFT JOIN account_sessions s ON a.email = s.email {where_sql}",
                params,
            ).fetchone()
            filtered_total = int(total_row["cnt"] or 0) if total_row else 0

            rows = conn.execute(
                f"""
                SELECT a.*,
                       s.access_token, s.token_exp, s.openai_created_ts, s.plan_exp, s.plan_expires_at,
                       (CASE WHEN COALESCE(s.storage_state_json, '') != '' THEN 1 ELSE 0 END) AS has_storage_state,
                       s.has_session, s.promo_eligible, s.team_role,
                       s.liveness_status, s.iq_status, s.iq_difficulty, s.iq_json, s.quota_json,
                       s.promo_json, s.trial_json,
                       s.paylink_url, s.paylink_mode
                FROM accounts a
                LEFT JOIN account_sessions s ON a.email = s.email
                {where_sql}
                ORDER BY {order_expr}, a.email ASC
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, offset],
            ).fetchall()

        return {
            "items": [_account_row_to_api_summary(r) for r in rows],
            "total": filtered_total,
            "page": page,
            "page_size": page_size,
            "stats": self.get_stats(),
            "groups": self.list_groups(),
        }

    def list_all_accounts(self) -> list[MailAccount]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT * FROM accounts ORDER BY created_at ASC, email ASC").fetchall()
            return [row_to_mail_account(r) for r in rows]

    def list_all_sessions(self) -> dict[str, dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT * FROM account_sessions").fetchall()
            return {str(r["email"]): _rehydrate_session_row(r) for r in rows}


__all__ = [
    "AccountsRepo",
    "_AccountRecord",
    "_CORE_SESSION_KEYS",
    "_CaseInsensitiveEmailDict",
    "_SESSION_JSON_NOISE_KEYS_LOWER",
    "_SQLITE_IN_CHUNK",
    "_STATS_CACHE_TTL_SECONDS",
    "_STORAGE_STATE_NOISE_PREFIXES",
    "_TEAM_ROLE_WEIGHTS",
    "_account_row_to_api_summary",
    "_apply_clear_fields",
    "_compute_promo_eligible_flag",
    "_iter_chunks",
    "_json_dumps",
    "_json_loads",
    "_parse_int",
    "_rehydrate_session_row",
    "_row_to_account_record",
    "_split_session_payload",
    "_strip_session_noise",
    "build_account_filter_clause",
    "compact_session_json",
    "compact_storage_state_json",
    "extract_plan_expiry",
    "extract_team_role",
    "jwt_exp_unix",
    "normalize_account_upsert_row",
    "parse_iso_to_unix",
    "parse_storage_state_cookies",
    "row_to_mail_account",
    "session_cols_to_row",
]
