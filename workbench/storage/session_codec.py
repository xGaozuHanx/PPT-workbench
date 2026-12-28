"""Stateless account/session encoding, compaction, projection, and SQL filter facade.

Re-exports symbols from modular submodules:
  - ``session_compaction``: JSON/storage_state compaction, JWT/plan expiry, team role
  - ``account_presenter``: row <-> model/session/API summary projections
  - ``account_query_builder``: dynamic SQL WHERE/ORDER BY clause construction
"""
from __future__ import annotations

from .account_presenter import (
    _account_row_to_api_summary,
    _apply_clear_fields,
    _rehydrate_session_row,
    _row_to_account_record,
    _split_session_payload,
    normalize_account_upsert_row,
    row_to_mail_account,
    session_cols_to_row,
)
from .account_query_builder import build_account_filter_clause
from .session_compaction import (
    _AccountRecord,
    _CORE_SESSION_KEYS,
    _CaseInsensitiveEmailDict,
    _SESSION_JSON_NOISE_KEYS_LOWER,
    _SQLITE_IN_CHUNK,
    _STORAGE_STATE_NOISE_PREFIXES,
    _TEAM_ROLE_WEIGHTS,
    _compute_promo_eligible_flag,
    _iter_chunks,
    _json_dumps,
    _json_loads,
    _parse_int,
    _strip_session_noise,
    compact_session_json,
    compact_storage_state_json,
    extract_plan_expiry,
    extract_team_role,
    jwt_exp_unix,
    parse_iso_to_unix,
    parse_storage_state_cookies,
)

__all__ = [
    "_AccountRecord",
    "_CORE_SESSION_KEYS",
    "_CaseInsensitiveEmailDict",
    "_SESSION_JSON_NOISE_KEYS_LOWER",
    "_SQLITE_IN_CHUNK",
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
