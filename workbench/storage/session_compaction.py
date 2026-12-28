"""Session/storage_state compaction, JWT/plan expiry, and team role helpers."""
from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Iterator

from core.app_models import MailAccount
from core.core_utils import decode_jwt_payload

_SQLITE_IN_CHUNK = 500

_CORE_SESSION_KEYS = frozenset(
    {
        "access_token",
        "accessToken",
        "token_exp",
        "openai_created_ts",
        "plan_exp",
        "plan_expires_at",
        "session_json",
        "storage_state_json",
        "liveness_status",
        "iq_status",
        "iq_difficulty",
        "iq_json",
        "quota_json",
        "promo_json",
        "trial_json",
        "paylink_url",
        "paylink_mode",
        "promo_eligible",
        "has_session",
        "team_role",
        "url",
        "checkout_url",
        "payment_link_type",
    }
)

_STORAGE_STATE_NOISE_PREFIXES = (
    "statsig.",
    "statsig_",
    "dd_cookie_test",
    "datadog.",
    "datadog_",
    "sentry.",
    "intercom.",
    "segment.",
    "ajs_",
)

_SESSION_JSON_NOISE_KEYS_LOWER = frozenset(
    {
        "marketingeligibility",
        "marketing_eligibility",
        "rumviewtags",
        "rum_view_tags",
        "warning_banner",
        "warningbanner",
        "banners",
        "announcement",
        "announcements",
        "featureflags",
        "feature_flags",
        "experiments",
        "statsig",
        "statsigvalues",
        "statsig_values",
        "onboarding",
        "tooltips",
        "promobanner",
        "promotions_banner",
        "cookieconsent",
        "upsell",
        "upsells",
        "surveys",
    }
)

_TEAM_ROLE_WEIGHTS: dict[str, int] = {
    "primary_owner": 5,
    "co_owner": 4,
    "owner": 3,
    "admin": 2,
    "member": 1,
}


def _iter_chunks(items: list[str], chunk_size: int = _SQLITE_IN_CHUNK) -> Iterator[list[str]]:
    step = max(1, int(chunk_size))
    for i in range(0, len(items), step):
        yield items[i : i + step]


def parse_storage_state_cookies(storage_state_json: str | dict[str, Any] | None) -> list[dict[str, Any]]:
    """Extract normalized cookie dicts from a Playwright storage_state JSON string or mapping."""
    if not storage_state_json:
        return []
    if isinstance(storage_state_json, dict):
        parsed: Any = storage_state_json
    else:
        raw = str(storage_state_json).strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except Exception:
            return []
    if isinstance(parsed, list):
        cookies = parsed
    elif isinstance(parsed, dict):
        cookies = parsed.get("cookies")
    else:
        return []
    if not isinstance(cookies, list):
        return []
    return [dict(c) for c in cookies if isinstance(c, dict) and str(c.get("name") or "").strip()]


def compact_storage_state_json(value: str | dict[str, Any]) -> str:
    """Strip disposable experiment/telemetry caches (e.g. statsig.cached.evaluations.*) from storage_state_json.

    All authentication cookies and non-disposable localStorage keys are preserved intact.
    """
    if isinstance(value, dict):
        state: Any = value
        raw = ""
    else:
        raw = str(value or "")
        if not raw:
            return ""
        low = raw.lower()
        has_noise = any(p in low for p in _STORAGE_STATE_NOISE_PREFIXES)
        if not has_noise:
            return raw
        try:
            state = json.loads(raw)
        except Exception:
            return raw

    if not isinstance(state, dict):
        return raw if raw else json.dumps(state, ensure_ascii=False, separators=(",", ":"))

    changed = isinstance(value, dict)
    origins = state.get("origins")
    if isinstance(origins, list):
        new_origins: list[Any] = []
        for origin in origins:
            if not isinstance(origin, dict):
                new_origins.append(origin)
                continue
            local_storage = origin.get("localStorage")
            if not isinstance(local_storage, list):
                new_origins.append(origin)
                continue
            kept = [
                item
                for item in local_storage
                if not (
                    isinstance(item, dict)
                    and str(item.get("name") or "").strip().lower().startswith(_STORAGE_STATE_NOISE_PREFIXES)
                )
            ]
            if len(kept) != len(local_storage):
                origin_copy = dict(origin)
                origin_copy["localStorage"] = kept
                new_origins.append(origin_copy)
                changed = True
            else:
                new_origins.append(origin)
        if changed:
            state = dict(state)
            state["origins"] = new_origins

    if not changed and raw:
        return raw
    return json.dumps(state, ensure_ascii=False, separators=(",", ":"))


def _strip_session_noise(node: Any, _depth: int = 0) -> tuple[Any, bool]:
    if _depth > 6 or not isinstance(node, dict):
        return node, False
    changed = False
    out: dict[str, Any] = {}
    for k, v in node.items():
        if str(k).strip().lower() in _SESSION_JSON_NOISE_KEYS_LOWER:
            changed = True
            continue
        if isinstance(v, dict):
            sub, sub_changed = _strip_session_noise(v, _depth + 1)
            out[k] = sub
            if sub_changed:
                changed = True
        else:
            out[k] = v
    return (out if changed else node), changed


def compact_session_json(value: str | dict[str, Any]) -> str:
    """Strip pure UI/marketing/telemetry bloat from session_json while preserving all auth & plan fields."""
    if isinstance(value, dict):
        cleaned, _ = _strip_session_noise(value)
        return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
    raw = str(value or "")
    if not raw:
        return ""
    stripped = raw.strip()
    if not stripped.startswith("{"):
        return raw
    try:
        parsed = json.loads(stripped)
    except Exception:
        return raw
    if not isinstance(parsed, dict):
        return raw
    cleaned, changed = _strip_session_noise(parsed)
    compact = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
    if changed or len(compact) < len(raw):
        return compact
    return raw


class _AccountRecord(dict):
    """Dict representation of an accounts row that also supports MailAccount attribute access."""

    _ATTR_ALIASES = {
        "password": "mail_password",
        "group": "group_name",
    }

    def __getattr__(self, name: str) -> Any:
        if name in self:
            return self[name]
        alias = self._ATTR_ALIASES.get(name)
        if alias and alias in self:
            return self[alias]
        raise AttributeError(name)


class _CaseInsensitiveEmailDict(dict):
    """Dict keyed by lowercased email while supporting case-insensitive lookups (in / [] / get)."""

    def _norm(self, key: Any) -> str:
        return str(key or "").strip().lower()

    def __contains__(self, key: object) -> bool:
        return super().__contains__(self._norm(key))

    def __getitem__(self, key: str) -> Any:
        return super().__getitem__(self._norm(key))

    def get(self, key: str, default: Any = None) -> Any:
        return super().get(self._norm(key), default)


def jwt_exp_unix(token: str) -> int:
    parts = str(token or "").split(".")
    if len(parts) < 2:
        return 0
    try:
        raw = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")))
        return int(claims.get("exp") or 0) if isinstance(claims, dict) else 0
    except Exception:
        return 0


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, type(default)) else default
    except Exception:
        return default


def _parse_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def parse_iso_to_unix(value: Any) -> int:
    """Parse an ISO-8601 timestamp string into Unix seconds (0 if empty/invalid)."""
    raw = str(value or "").strip()
    if not raw:
        return 0
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = int(dt.timestamp())
        return ts if ts > 0 else 0
    except Exception:
        return 0


def _resolve_workspace_canonical_iso(w: dict[str, Any]) -> str:
    """Resolve authoritative billing period end ISO string (avoiding +6h webhook grace drift)."""
    active_until = str(w.get("active_until") or "").strip()
    if active_until:
        return active_until
    will_renew = w.get("will_renew")
    cancels_at = str(w.get("cancels_at") or "").strip()
    renews_at = str(w.get("renews_at") or "").strip()
    if will_renew is False and cancels_at:
        return cancels_at
    if cancels_at and not renews_at:
        return cancels_at
    if renews_at:
        return renews_at
    return str(w.get("expires_at") or "").strip()


def extract_plan_expiry(
    payload: dict[str, Any] | None,
    *,
    account_type: str = "",
    now_ts: int | None = None,
) -> tuple[int, str]:
    """Resolve the primary paid-subscription ``(unix_exp, iso_expires_at)`` from session/promo metadata."""
    if not isinstance(payload, dict):
        return 0, ""
    now_val = int(now_ts if now_ts is not None else time.time())
    acct_low = str(account_type or "").strip().lower()
    team_markers = ("team", "business", "enterprise", "edu")
    paid_markers = ("team", "business", "enterprise", "edu", "pro", "plus")

    workspaces: list[dict[str, Any]] = []
    has_checked_v4_workspaces = False
    for key in ("team_workspaces", "v4_workspaces"):
        items = payload.get(key)
        if isinstance(items, list):
            if key == "v4_workspaces" and len(items) > 0:
                has_checked_v4_workspaces = True
            workspaces.extend(w for w in items if isinstance(w, dict))
    promo_nested = payload.get("promo_json")
    if isinstance(promo_nested, str) and promo_nested.strip():
        promo_nested = _json_loads(promo_nested, {})
    if isinstance(promo_nested, dict):
        for key in ("team_workspaces", "v4_workspaces"):
            items = promo_nested.get(key)
            if isinstance(items, list):
                if key == "v4_workspaces" and len(items) > 0:
                    has_checked_v4_workspaces = True
                workspaces.extend(w for w in items if isinstance(w, dict))

    best_rank: tuple[int, int, int, int, int] | None = None
    best_pair: tuple[int, str] = (0, "")
    seen: set[tuple[str, str, str]] = set()
    for w in workspaces:
        iso_str = _resolve_workspace_canonical_iso(w)
        exp_ts = parse_iso_to_unix(iso_str)
        if exp_ts <= 0:
            continue
        plan = str(w.get("plan_type") or "").strip().lower()
        structure = str(w.get("structure") or "").strip().lower()
        dedup_key = (str(w.get("account_id") or ""), plan, iso_str)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        is_team = any(m in plan for m in team_markers) or (
            structure == "workspace" and plan not in ("", "free", "guest")
        )
        is_pro = (not is_team) and ("pro" in plan)
        is_plus = (not is_team) and ("plus" in plan)
        is_paid = is_team or is_pro or is_plus or any(m in plan for m in paid_markers)
        if not is_paid:
            continue

        is_active = 1 if (bool(w.get("active", True)) and not bool(w.get("deactivated", False))) else 0
        not_expired = 1 if exp_ts > now_val else 0
        tier_weight = 3 if is_team else (2 if is_pro else (1 if is_plus else 0))
        matches_acct = 0
        if acct_low in team_markers and is_team:
            matches_acct = 1
        elif acct_low == "pro" and is_pro:
            matches_acct = 1
        elif acct_low == "plus" and is_plus:
            matches_acct = 1

        rank = (is_active, not_expired, matches_acct, tier_weight, exp_ts)
        if best_rank is None or rank > best_rank:
            best_rank = rank
            best_pair = (exp_ts, iso_str)

    if best_pair[0] > 0:
        return best_pair

    # Also check team_seat_stats.active_until / expires_at if present
    seat_stats = payload.get("team_seat_stats") or (promo_nested.get("team_seat_stats") if isinstance(promo_nested, dict) else None)
    if isinstance(seat_stats, dict) and acct_low != "free":
        seat_iso = str(seat_stats.get("active_until") or seat_stats.get("expires_at") or "").strip()
        seat_ts = parse_iso_to_unix(seat_iso)
        if seat_ts > 0:
            return seat_ts, seat_iso

    # If v4_workspaces was definitively checked and contains zero paid workspaces, do not keep stale plan_exp
    if has_checked_v4_workspaces:
        return 0, ""

    explicit_iso = str(payload.get("plan_expires_at") or "").strip()
    explicit_exp = _parse_int(payload.get("plan_exp"))
    if explicit_exp <= 0 and explicit_iso:
        explicit_exp = parse_iso_to_unix(explicit_iso)
    return (explicit_exp, explicit_iso) if explicit_exp > 0 else (0, "")


def _compute_promo_eligible_flag(promo_obj: dict[str, Any], trial_obj: dict[str, Any]) -> int:
    """Return materialized tri-state promo eligibility: 1=eligible, -1=explicitly not_eligible, 0=unknown."""
    if trial_obj.get("trial_check_eligible") is True:
        return 1
    if promo_obj.get("promo_eligible") is True:
        return 1
    eligible_list = promo_obj.get("promo_eligible_coupons")
    if isinstance(eligible_list, list) and any(str(x or "").strip() for x in eligible_list):
        return 1
    v4_list = promo_obj.get("v4_campaigns") or promo_obj.get("promo_v4_campaigns")
    if isinstance(v4_list, list) and any(str(x or "").strip() for x in v4_list):
        return 1
    if str(promo_obj.get("promo_team_status") or "").strip().lower() == "eligible":
        return 1
    if str(promo_obj.get("promo_plus_status") or "").strip().lower() == "eligible":
        return 1
    if promo_obj.get("promo_eligible") is False:
        return -1
    summary_st = str(promo_obj.get("promo_summary_state") or promo_obj.get("promo_status") or "").strip().lower()
    if summary_st in ("not_eligible", "redeemed", "offline"):
        return -1
    return 0


def extract_team_role(
    promo_obj: dict[str, Any] | None,
    *,
    session_json: str = "",
    access_token: str = "",
) -> str:
    """Resolve normalized Team workspace role (primary_owner / co_owner / owner / admin / member / '')."""
    promo = promo_obj if isinstance(promo_obj, dict) else {}
    explicit = str(promo.get("team_role") or "").strip().lower()
    if explicit in _TEAM_ROLE_WEIGHTS:
        return explicit

    ws_list: list[dict[str, Any]] = []
    for key in ("team_workspaces", "v4_workspaces"):
        raw = promo.get(key)
        if isinstance(raw, list):
            for w in raw:
                if not isinstance(w, dict):
                    continue
                if key == "v4_workspaces":
                    plan = str(w.get("plan_type") or "").strip().lower()
                    struct = str(w.get("structure") or "").strip().lower()
                    if not (
                        any(m in plan for m in ("team", "business", "enterprise", "edu"))
                        or (struct == "workspace" and plan not in ("", "free", "guest"))
                    ):
                        continue
                ws_list.append(w)
            if ws_list:
                break
    if not ws_list:
        return ""

    uid = ""
    if session_json:
        sj = _json_loads(session_json, {})
        if isinstance(sj, dict) and isinstance(sj.get("user"), dict):
            uid = str((sj["user"]).get("id") or "").strip()
    if not uid and access_token:
        claims = decode_jwt_payload(access_token)
        if isinstance(claims, dict):
            auth_block = claims.get("https://api.openai.com/auth")
            if isinstance(auth_block, dict):
                uid = str(auth_block.get("chatgpt_user_id") or auth_block.get("user_id") or "").strip()

    active_ws = [w for w in ws_list if bool(w.get("active", True)) and not bool(w.get("deactivated", False))]
    candidates = active_ws or ws_list
    best = ""
    best_score = 0
    for w in candidates:
        role = str(w.get("team_role") or "").strip().lower()
        owner_id = str(w.get("account_owner_id") or "").strip()
        raw_role = str(w.get("role") or w.get("account_user_role") or "").strip().lower()
        if w.get("is_primary_owner") is True or (owner_id and uid and owner_id == uid):
            role = "primary_owner"
        elif not role:
            if raw_role in ("primary-owner", "primary_owner"):
                role = "primary_owner"
            elif raw_role in ("account-owner", "owner", "co-owner", "co_owner"):
                role = "co_owner" if (owner_id and uid) else "owner"
            elif raw_role in ("account-admin", "admin"):
                role = "admin"
            elif raw_role in ("standard-user", "standard_user", "member", "account-member", "user"):
                role = "member"
        score = _TEAM_ROLE_WEIGHTS.get(role, 0)
        if score > best_score:
            best_score = score
            best = role
    return best

