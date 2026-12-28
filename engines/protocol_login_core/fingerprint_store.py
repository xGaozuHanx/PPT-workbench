"""Sticky per-account browser profiles shared by every standalone HTTP stage.

The profile implementation is vendored from the registration project so this
service remains independent from the parent application at runtime.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import re
import shutil
import sqlite3
import threading
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .http_backend import DEFAULT_BACKEND, is_chromium_impersonate, is_impersonate_supported
from .sqlite_pool import SQLiteConnectionPool, get_db_file_lock, init_wal_once
from .register_profile import (
    Profile,
    apply_region_fingerprint,
    choose_tls_impersonate,
    profile_from_json,
    profile_headers,
    profile_summary,
    profile_to_json,
    random_profile,
    validate_profile,
)


STORE_PATH = Path(__file__).resolve().parents[2] / "state_data" / "protocol_fingerprint_profiles.json"
DB_STORE_PATH = Path(__file__).resolve().parents[2] / "state_data" / "protocol_fingerprints.db"
_DEFAULT_DB_STORE_PATH = str(DB_STORE_PATH.resolve())
_DB_READY_PATH = ""
_MEM_CACHE: dict[str, dict[str, Any]] = {}
_PERSISTENT_DB_POOL: bool | str = "auto"
_DB_POOL_PATH = ""
_DB_POOL: SQLiteConnectionPool | None = None


def _db_lock() -> threading.RLock:
    return get_db_file_lock(DB_STORE_PATH)


def _should_use_persistent_pool(resolved_path: str) -> bool:
    if _PERSISTENT_DB_POOL is True:
        return True
    if _PERSISTENT_DB_POOL == "auto":
        return resolved_path == _DEFAULT_DB_STORE_PATH
    return False


def set_persistent_db_pool(enabled: bool | str) -> None:
    """Enable/disable thread-local SQLite connection reuse for fingerprint_store.

    Pass `"auto"` to reuse connections only for the default production DB path
    (leaving monkeypatched temporary test DBs closed immediately on teardown).
    """
    global _PERSISTENT_DB_POOL
    with _db_lock():
        _PERSISTENT_DB_POOL = "auto" if enabled == "auto" else bool(enabled)
        if _DB_POOL is not None:
            _DB_POOL.set_persistent(_should_use_persistent_pool(_DB_POOL_PATH))


def close_db_connections() -> None:
    """Close any pooled SQLite connections held by fingerprint_store."""
    with _db_lock():
        if _DB_POOL is not None:
            _DB_POOL.close_all()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _decode_profile_json(raw: Any) -> tuple[dict[str, Any] | None, str]:
    """Decode single- or legacy double-encoded profile JSON into ``(dict_obj, canonical_json_str)``."""
    val = raw
    for _ in range(3):
        if isinstance(val, (str, bytes, bytearray)):
            text = val.decode("utf-8", errors="replace") if isinstance(val, (bytes, bytearray)) else val
            if not text.strip():
                return None, ""
            try:
                val = json.loads(text)
            except Exception:
                return None, ""
        else:
            break
    if not isinstance(val, dict):
        return None, ""
    canonical = json.dumps(val, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return val, canonical


def _encode_profile_json(raw: Any) -> str:
    """Serialize a profile dict or JSON string as a single-layer canonical JSON string."""
    if isinstance(raw, str):
        parsed, canonical = _decode_profile_json(raw)
        if parsed is not None:
            return canonical
        trimmed = raw.strip()
        return trimmed if trimmed else "{}"
    if isinstance(raw, dict):
        return json.dumps(raw, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return "{}"


def _safe_rollback(conn: sqlite3.Connection) -> None:
    if getattr(conn, "in_transaction", False):
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass


def _account_key(account_id: str) -> str:
    return hashlib.sha256(_text(account_id).encode("utf-8")).hexdigest()


def _device_id(account_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"direct-bind:{_text(account_id)}"))


def _profile_id(profile: Profile, device_id: str) -> str:
    material = f"{profile_to_json(profile)}\n{_text(device_id)}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:16]


def _device_identity(account_id: str, platform_os: str) -> tuple[str, str]:
    digest = hashlib.blake2s(
        f"{platform_os}:{_text(account_id)}".encode("utf-8"), digest_size=8
    ).digest()
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    suffix = "".join(alphabet[item % len(alphabet)] for item in digest[:7])
    if platform_os == "macOS":
        name = f"iMac-{suffix[:5]}"
        separator = ":"
    else:
        prefix = ("DESKTOP", "LAPTOP", "USER-PC")[digest[7] % 3]
        name = f"{prefix}-{suffix}"
        separator = "-"
    mac = bytearray(digest[:6])
    mac[0] = (mac[0] | 0x02) & 0xFE
    return name, separator.join(f"{part:02X}" for part in mac)


def _read_store(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    accounts = payload.get("accounts")
    if not isinstance(accounts, dict):
        return None
    return {"version": 3, "accounts": accounts}


def audit_fingerprint(profile: Profile, device_id: str) -> dict[str, Any]:
    """Validate cross-layer fields before the first outbound request."""
    validation = validate_profile(profile)
    errors = list(validation.errors)
    try:
        uuid.UUID(_text(device_id))
    except (ValueError, AttributeError):
        errors.append("device id must be a UUID")
    headers = profile_headers(profile, high_entropy=True)
    if headers.get("user-agent") != profile.user_agent:
        errors.append("profile user-agent header drift")
    if (headers.get("sec-ch-ua") or "") != (profile.sec_ch_ua or ""):
        errors.append("profile sec-ch-ua header drift")
    if headers.get("accept-language") != profile.locale:
        errors.append("profile locale header drift")
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": list(validation.warnings),
        "fingerprint_id": _profile_id(profile, device_id),
    }


def _ensure_account_fingerprint(
    store: dict[str, Any], account_id: str, region: str
) -> tuple[Profile, str, bool]:
    raw_account_id = _text(account_id)
    if not raw_account_id:
        raise ValueError("account id is required for fingerprint allocation")
    key = _account_key(raw_account_id)
    accounts = store["accounts"]
    old_entry = accounts.get(key)
    entry = dict(old_entry) if isinstance(old_entry, dict) else {}
    profile: Profile | None = None
    if entry:
        try:
            profile = profile_from_json(entry.get("profile"))
        except ValueError:
            profile = None
    explicit_region = _text(region).upper()
    requested_region = explicit_region or (profile.region if profile is not None else "US") or "US"
    dirty = False
    if profile is None:
        profile = random_profile(region=requested_region)
        dirty = True
    elif profile.browser in {"chrome", "edge"} and profile.browser_major == 144:
        # The bundled curl transport has no chrome144 preset. Replace the old
        # mixed UA144/TLS142 snapshot once, then keep the upgraded identity sticky.
        device_name, mac_address = profile.device_name, profile.mac_address
        profile = random_profile(
            region=requested_region,
            browser=profile.browser,
            platform_os=profile.platform_os,
            chrome_major=146,
            hardware_profile=profile.hardware_profile,
        )
        profile.device_name = device_name
        profile.mac_address = mac_address
        dirty = True
    validation = validate_profile(profile)
    if not validation.valid:
        raise ValueError("fingerprint profile mismatch: " + "; ".join(validation.errors))
    device_id = _text(entry.get("device_id")) or _device_id(raw_account_id)
    # Account/browser identity belongs to bind/payment pool 1. Link pool 2 may
    # use another exit country, but must not rewrite this sticky profile.
    if profile.region != requested_region:
        apply_region_fingerprint(profile, requested_region)
        dirty = True
    expected_tls = choose_tls_impersonate(
        browser=profile.browser,
        chrome_major=profile.browser_major,
        platform_os=profile.platform_os,
    )
    if profile.tls_impersonate != expected_tls:
        profile.tls_impersonate = expected_tls
        dirty = True
    if not profile.device_name or not profile.mac_address:
        profile.device_name, profile.mac_address = _device_identity(
            raw_account_id, profile.platform_os
        )
        dirty = True
    audit = audit_fingerprint(profile, device_id)
    if not audit["ok"]:
        raise ValueError("fingerprint bundle mismatch: " + "; ".join(audit["errors"]))
    serialized = profile_to_json(profile)
    now = datetime.now(timezone.utc).isoformat()
    updated = {
        **entry,
        "created_at": entry.get("created_at") or now,
        "device_id": device_id,
        "fingerprint_id": audit["fingerprint_id"],
        "profile": serialized,
    }
    if (
        updated.get("device_id") != entry.get("device_id")
        or updated.get("fingerprint_id") != entry.get("fingerprint_id")
        or updated.get("profile") != entry.get("profile")
    ):
        dirty = True
    if dirty:
        updated["updated_at"] = now
        accounts[key] = updated
    return profile, device_id, dirty


def _connect_db() -> Any:
    global _DB_POOL, _DB_POOL_PATH
    with _db_lock():
        resolved = str(DB_STORE_PATH.resolve())
        want_persistent = _should_use_persistent_pool(resolved)
        if _DB_POOL is None or _DB_POOL_PATH != resolved:
            if _DB_POOL is not None:
                _DB_POOL.close_all()
            _DB_POOL = SQLiteConnectionPool(
                DB_STORE_PATH,
                timeout=15.0,
                isolation_level=None,
                persistent=want_persistent,
            )
            _DB_POOL_PATH = resolved
        elif _DB_POOL.persistent != want_persistent:
            _DB_POOL.set_persistent(want_persistent)
        pool = _DB_POOL
    return pool.connect()


def _ensure_db_initialized() -> None:
    global _DB_READY_PATH
    resolved = str(DB_STORE_PATH.resolve())
    if _DB_READY_PATH == resolved:
        return
    with _db_lock():
        if _DB_READY_PATH == resolved:
            return
        conn = _connect_db()
        try:
            init_wal_once(conn)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS account_fingerprints (
                    account_key TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    fingerprint_id TEXT NOT NULL,
                    profile_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS account_stripe_identities (
                    account_key TEXT PRIMARY KEY,
                    guid TEXT NOT NULL DEFAULT '',
                    muid TEXT NOT NULL DEFAULT '',
                    m_cookie TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cnt = int(conn.execute("SELECT COUNT(*) FROM account_fingerprints").fetchone()[0] or 0)
            if cnt == 0:
                legacy = _read_store(STORE_PATH) or _read_store(STORE_PATH.with_suffix(".json.bak"))
                if legacy and isinstance(legacy.get("accounts"), dict):
                    seed_rows: list[tuple[str, str, str, str, str, str]] = []
                    now_iso = datetime.now(timezone.utc).isoformat()
                    for k, entry in legacy["accounts"].items():
                        if not isinstance(entry, dict):
                            continue
                        raw_prof = entry.get("profile")
                        parsed_prof, canonical_prof = _decode_profile_json(raw_prof)
                        if parsed_prof is None:
                            continue
                        seed_rows.append(
                            (
                                str(k),
                                _text(entry.get("device_id")),
                                _text(entry.get("fingerprint_id")),
                                canonical_prof,
                                _text(entry.get("created_at")) or now_iso,
                                _text(entry.get("updated_at")) or now_iso,
                            )
                        )
                    if seed_rows:
                        conn.executemany(
                            """
                            INSERT OR IGNORE INTO account_fingerprints (
                                account_key, device_id, fingerprint_id, profile_json, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            seed_rows,
                        )
            conn.execute("COMMIT")
            _DB_READY_PATH = resolved
        except BaseException:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()


def _fetch_entries_by_keys(keys: list[str]) -> dict[str, dict[str, Any]]:
    _ensure_db_initialized()
    out: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for k in keys:
        hit = _MEM_CACHE.get(k)
        if hit is not None:
            out[k] = dict(hit)
        else:
            missing.append(k)
    if not missing:
        return out
    conn = _connect_db()
    try:
        placeholders = ",".join("?" for _ in missing)
        rows = conn.execute(
            f"""
            SELECT account_key, device_id, fingerprint_id, profile_json, created_at, updated_at
            FROM account_fingerprints WHERE account_key IN ({placeholders})
            """,
            tuple(missing),
        ).fetchall()
    finally:
        conn.close()
    for ak, did, fid, pjson, cat, uat in rows:
        prof_dict, canonical_prof = _decode_profile_json(pjson)
        if prof_dict is None:
            continue
        entry = {
            "device_id": str(did),
            "fingerprint_id": str(fid),
            "profile": canonical_prof,
            "created_at": str(cat),
            "updated_at": str(uat),
        }
        if len(_MEM_CACHE) > 8192:
            _MEM_CACHE.clear()
        _MEM_CACHE[str(ak)] = dict(entry)
        out[str(ak)] = entry
    return out


def _upsert_dirty_entries(dirty_map: dict[str, dict[str, Any]]) -> None:
    if not dirty_map:
        return
    _ensure_db_initialized()
    rows: list[tuple[str, str, str, str, str, str]] = []
    now_iso = datetime.now(timezone.utc).isoformat()
    for ak, entry in dirty_map.items():
        pjson = _encode_profile_json(entry.get("profile"))
        rows.append(
            (
                ak,
                _text(entry.get("device_id")),
                _text(entry.get("fingerprint_id")),
                pjson,
                _text(entry.get("created_at")) or now_iso,
                _text(entry.get("updated_at")) or now_iso,
            )
        )
    conn = _connect_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            """
            INSERT OR REPLACE INTO account_fingerprints (
                account_key, device_id, fingerprint_id, profile_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.execute("COMMIT")
    except BaseException:
        _safe_rollback(conn)
        raise
    finally:
        conn.close()
    if len(_MEM_CACHE) > 8192:
        _MEM_CACHE.clear()
    for ak, entry in dirty_map.items():
        _MEM_CACHE[ak] = dict(entry)


def get_account_fingerprints(
    items: list[dict[str, Any]],
) -> list[tuple[Profile, str]]:
    """Allocate up to 500 sticky profiles backed by SQLite WAL single-row writes."""
    if not isinstance(items, list) or not items:
        return []
    if len(items) > 500:
        raise ValueError("fingerprint batch cannot exceed 500 accounts")
    req_keys = [_account_key(_text(it.get("account_id"))) for it in items if _text(it.get("account_id"))]
    with _db_lock():
        accounts = _fetch_entries_by_keys(list(dict.fromkeys(req_keys)))
        store = {"version": 3, "accounts": accounts}
        results: list[tuple[Profile, str]] = []
        dirty_map: dict[str, dict[str, Any]] = {}
        for item in items:
            raw_aid = _text(item.get("account_id"))
            profile, device_id, changed = _ensure_account_fingerprint(
                store,
                raw_aid,
                _text(item.get("region")) if "region" in item else "US",
            )
            results.append((profile, device_id))
            if changed:
                ak = _account_key(raw_aid)
                dirty_map[ak] = store["accounts"][ak]
        if dirty_map:
            _upsert_dirty_entries(dirty_map)
        return results


def get_account_fingerprint(
    account_id: str,
    *,
    region: str = "US",
    proxy: str = "",
) -> tuple[Profile, str]:
    """Return one persistent registration Profile and device id per account."""
    del proxy  # Region is fixed by the bind/payment role, never inferred here.
    return get_account_fingerprints(
        [{"account_id": account_id, "region": region}]
    )[0]


def email_fingerprint_key(email: str) -> str:
    """Canonical fingerprint storage key for pre-login email identity."""
    norm = _text(email).lower()
    return f"email:{norm}" if norm else ""


def resolve_sticky_fingerprint(
    account_id: str = "",
    *,
    email: str = "",
    region: str = "US",
    sticky: bool = True,
) -> tuple[Profile, str]:
    """Resolve one consistent ``(Profile, device_id)`` across login, eligibility, checkout, and payment.

    When ``sticky=False``, returns an ephemeral consistent profile and fresh UUID4
    ``device_id`` without touching SQLite.  When ``sticky=True``, resolves by
    ``account_id`` first and falls back to ``email:<lower>``, automatically
    bridging the two keys so login -> eligibility -> checkout -> payment always
    share the exact same ``Profile`` and ``oai-did``.
    """
    raw_aid = _text(account_id)
    raw_ekey = email_fingerprint_key(email)
    req_region = _text(region).upper() or "US"

    if not sticky:
        prof = random_profile(region=req_region)
        ephemeral_did = str(uuid.uuid4())
        if not prof.device_name or not prof.mac_address:
            prof.device_name, prof.mac_address = _device_identity(
                raw_aid or raw_ekey or ephemeral_did, prof.platform_os
            )
        return prof, ephemeral_did

    if not raw_aid and not raw_ekey:
        raise ValueError("account id or email is required for sticky fingerprint allocation")

    aid_hash = _account_key(raw_aid) if raw_aid else ""
    ekey_hash = _account_key(raw_ekey) if raw_ekey else ""
    lookup_keys = [k for k in (aid_hash, ekey_hash) if k]

    with _db_lock():
        accounts = _fetch_entries_by_keys(list(dict.fromkeys(lookup_keys)))
        store = {"version": 3, "accounts": accounts}
        dirty_map: dict[str, dict[str, Any]] = {}

        if raw_aid and raw_ekey:
            has_aid = aid_hash in accounts
            has_ekey = ekey_hash in accounts
            if not has_aid and has_ekey:
                # Account was first profiled at login time by email; promote that
                # exact (profile, device_id) snapshot onto the JWT account_id key.
                accounts[aid_hash] = dict(accounts[ekey_hash])
                dirty_map[aid_hash] = accounts[aid_hash]
            profile, device_id, changed = _ensure_account_fingerprint(store, raw_aid, _text(region))
            if changed or aid_hash in dirty_map:
                dirty_map[aid_hash] = store["accounts"][aid_hash]
            # Keep email alias synchronized so subsequent relogins reuse the exact same identity.
            cur_aid_entry = store["accounts"][aid_hash]
            if accounts.get(ekey_hash) != cur_aid_entry:
                accounts[ekey_hash] = dict(cur_aid_entry)
                dirty_map[ekey_hash] = accounts[ekey_hash]
        else:
            primary_raw = raw_aid or raw_ekey
            primary_hash = _account_key(primary_raw)
            profile, device_id, changed = _ensure_account_fingerprint(store, primary_raw, _text(region))
            if changed:
                dirty_map[primary_hash] = store["accounts"][primary_hash]

        if dirty_map:
            _upsert_dirty_entries(dirty_map)
        return profile, device_id


def bind_account_fingerprint_alias(
    source_key: str,
    target_key: str,
    *,
    device_id: str = "",
) -> bool:
    """Mirror a sticky fingerprint record from ``source_key`` (e.g. ``email:...``) to ``target_key`` (``account_id``).

    Preserves an already-existing ``target_key`` record so legacy accounts keep
    their established profile; binds new accounts immediately after login.
    """
    src_raw = _text(source_key)
    dst_raw = _text(target_key)
    if not src_raw or not dst_raw or src_raw == dst_raw:
        return False
    src_hash = _account_key(src_raw)
    dst_hash = _account_key(dst_raw)
    with _db_lock():
        existing = _fetch_entries_by_keys([src_hash, dst_hash])
        src_entry = existing.get(src_hash)
        if not isinstance(src_entry, dict):
            return False
        if isinstance(existing.get(dst_hash), dict):
            return False
        cloned = dict(src_entry)
        clean_did = _text(device_id)
        if clean_did:
            try:
                uuid.UUID(clean_did)
                cloned["device_id"] = clean_did
                try:
                    prof = profile_from_json(cloned.get("profile"))
                    if prof is not None:
                        cloned["fingerprint_id"] = _profile_id(prof, clean_did)
                except ValueError:
                    pass
            except ValueError:
                pass
        cloned["updated_at"] = datetime.now(timezone.utc).isoformat()
        _upsert_dirty_entries({dst_hash: cloned})
        return True


def apply_tls_override(
    fp_profile: dict[str, str] | None,
    tls_override: str = "",
    *,
    http_client: str = DEFAULT_BACKEND,
) -> dict[str, str]:
    """Apply an explicit browser impersonate override while keeping TLS, UA, and Client Hints self-consistent."""
    adapted = dict(fp_profile or {})
    target = _text(tls_override).lower()
    if not target:
        return adapted
    if not is_impersonate_supported(target, http_client):
        return adapted

    m = re.match(r"^(chrome|firefox|safari|edge)(\d+)(?:_(\d+))?$", target)
    if not m:
        adapted["tls_impersonate"] = target
        return adapted

    family = m.group(1)
    major = m.group(2)
    minor = m.group(3) or ""
    platform = str(adapted.get("platform") or "Windows").strip().strip('"') or "Windows"
    is_mac = platform.lower() == "macos"

    adapted["tls_impersonate"] = target
    if family == "firefox":
        full = f"{major}.0"
        ua = (
            f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:{full}) Gecko/20100101 Firefox/{full}"
            if is_mac
            else f"Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:{full}) Gecko/20100101 Firefox/{full}"
        )
        adapted["ua"] = ua
        adapted["major"] = major
        adapted["full"] = full
        adapted["sec_ch_ua"] = ""
        adapted["sec_ch_ua_full_version_list"] = ""
    elif family == "safari":
        if not minor and len(major) == 3:
            ver_major, ver_minor = major[:2], major[2:]
        else:
            ver_major, ver_minor = major, minor or "0"
        ver_dot = f"{ver_major}.{ver_minor}"
        adapted["platform"] = "macOS"
        adapted["navigator_platform"] = "MacIntel"
        adapted["ua"] = (
            f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            f"AppleWebKit/605.1.15 (KHTML, like Gecko) Version/{ver_dot} Safari/605.1.15"
        )
        adapted["major"] = ver_major
        adapted["full"] = ver_dot
        adapted["sec_ch_ua"] = ""
        adapted["sec_ch_ua_full_version_list"] = ""
    else:
        full = f"{major}.0.0.0"
        os_token = "Macintosh; Intel Mac OS X 10_15_7" if is_mac else "Windows NT 10.0; Win64; x64"
        if family == "edge":
            adapted["ua"] = (
                f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{full} Safari/537.36 Edg/{full}"
            )
            adapted["sec_ch_ua"] = (
                f'"Not;A=Brand";v="8", "Chromium";v="{major}", "Microsoft Edge";v="{major}"'
            )
            adapted["sec_ch_ua_full_version_list"] = (
                f'"Not;A=Brand";v="8.0.0.0", "Chromium";v="{full}", "Microsoft Edge";v="{full}"'
            )
        else:
            adapted["ua"] = (
                f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{full} Safari/537.36"
            )
            adapted["sec_ch_ua"] = (
                f'"Not;A=Brand";v="8", "Chromium";v="{major}", "Google Chrome";v="{major}"'
            )
            adapted["sec_ch_ua_full_version_list"] = (
                f'"Not;A=Brand";v="8.0.0.0", "Chromium";v="{full}", "Google Chrome";v="{full}"'
            )
        adapted["major"] = major
        adapted["full"] = full

    base_summary = _text(adapted.get("summary"))
    adapted["summary"] = (
        f"{base_summary} · override={target}" if base_summary else f"override={target}"
    )
    return adapted


def chromium_client_hint_headers(
    fp_profile: dict[str, str] | None,
    *,
    tls_target: str = "",
    ua: str = "",
    high_entropy: bool = False,
) -> dict[str, str]:
    """Return Chromium ``sec-ch-ua*`` headers when appropriate; empty dict for Firefox/Safari."""
    fp = dict(fp_profile or {})
    eff_tls = _text(tls_target) or _text(fp.get("tls_impersonate"))
    eff_ua = _text(ua) or _text(fp.get("ua"))
    if not is_chromium_impersonate(eff_tls, eff_ua):
        return {}

    major = _text(fp.get("major")) or "146"
    platform = (_text(fp.get("platform")) or "Windows").strip('"')
    sec_ch_ua = _text(fp.get("sec_ch_ua")) or (
        f'"Not;A=Brand";v="8", "Chromium";v="{major}", "Google Chrome";v="{major}"'
    )
    out = {
        "sec-ch-ua": sec_ch_ua,
        "sec-ch-ua-mobile": _text(fp.get("mobile")) or "?0",
        "sec-ch-ua-platform": f'"{platform}"',
    }
    if high_entropy:
        full = _text(fp.get("full")) or f"{major}.0.0.0"
        arch = _text(fp.get("arch")) or "x86"
        bitness = _text(fp.get("bitness")) or "64"
        plat_ver = _text(fp.get("platform_version")) or "15.0.0"
        full_list = _text(fp.get("sec_ch_ua_full_version_list")) or re.sub(
            rf'v="{re.escape(major)}"',
            f'v="{full}"',
            sec_ch_ua,
        )
        out.update(
            {
                "sec-ch-ua-arch": f'"{arch}"',
                "sec-ch-ua-bitness": f'"{bitness}"',
                "sec-ch-ua-model": '""',
                "sec-ch-ua-full-version": f'"{full}"',
                "sec-ch-ua-full-version-list": full_list,
                "sec-ch-ua-platform-version": f'"{plat_ver}"',
            }
        )
    return out


def reset_fingerprint_cache() -> None:
    """Clear in-memory fingerprint cache & schema readiness flag (must be called after DB restore)."""
    global _DB_READY_PATH
    with _db_lock():
        _MEM_CACHE.clear()
        _DB_READY_PATH = ""
        if _DB_POOL is not None:
            _DB_POOL.close_all()


def optimize_fingerprint_store(region: str = "") -> dict[str, int]:
    """Migrate stored profiles in SQLite WAL in one pass and one atomic write.

    When ``region`` is empty, preserve each account's persisted region instead of overwriting
    non-US sticky regional fingerprints.
    """
    requested_region = _text(region).upper()
    with _db_lock():
        _ensure_db_initialized()
        conn = _connect_db()
        try:
            rows = conn.execute(
                "SELECT account_key, device_id, fingerprint_id, profile_json, created_at, updated_at FROM account_fingerprints"
            ).fetchall()
        finally:
            conn.close()

        dirty_map: dict[str, dict[str, Any]] = {}
        scanned = migrated = invalid = 0
        for key, did, fid, pjson, cat, uat in rows:
            scanned += 1
            try:
                prof_dict, canonical_prof = _decode_profile_json(pjson)
                if prof_dict is None:
                    invalid += 1
                    continue
                profile = profile_from_json(prof_dict)
            except Exception:
                invalid += 1
                continue
            if profile is None:
                invalid += 1
                continue
            entry = {
                "device_id": str(did),
                "fingerprint_id": str(fid),
                "profile": canonical_prof,
                "created_at": str(cat),
                "updated_at": str(uat),
            }
            changed = (str(pjson or "") != canonical_prof)
            target_region = requested_region or (profile.region or "US")
            if profile.browser in {"chrome", "edge"} and profile.browser_major == 144:
                device_name, mac_address = profile.device_name, profile.mac_address
                profile = random_profile(
                    region=target_region,
                    browser=profile.browser,
                    platform_os=profile.platform_os,
                    chrome_major=146,
                    hardware_profile=profile.hardware_profile,
                )
                profile.device_name = device_name
                profile.mac_address = mac_address
                changed = True
            if requested_region and profile.region != requested_region:
                apply_region_fingerprint(profile, requested_region)
                changed = True
            expected_tls = choose_tls_impersonate(
                browser=profile.browser,
                chrome_major=profile.browser_major,
                platform_os=profile.platform_os,
            )
            if profile.tls_impersonate != expected_tls:
                profile.tls_impersonate = expected_tls
                changed = True
            device_id = _text(entry.get("device_id"))
            audit = audit_fingerprint(profile, device_id)
            if not audit["ok"]:
                invalid += 1
                continue
            serialized = profile_to_json(profile)
            if (
                serialized != entry.get("profile")
                or audit["fingerprint_id"] != entry.get("fingerprint_id")
            ):
                changed = True
            if changed:
                entry["profile"] = serialized
                entry["fingerprint_id"] = audit["fingerprint_id"]
                entry["updated_at"] = datetime.now(timezone.utc).isoformat()
                dirty_map[str(key)] = entry
                migrated += 1
        if dirty_map:
            _upsert_dirty_entries(dirty_map)
        return {"scanned": scanned, "migrated": migrated, "invalid": invalid}


def extractor_profile(profile: Profile, device_id: str = "") -> dict[str, str]:
    """Adapt a registration Profile to the link extractor's header schema."""
    headers = profile_headers(profile, high_entropy=True)
    return {
        "name": f"register:{profile.browser}/{profile.browser_full_version}:{profile.hardware_profile}",
        "ua": profile.user_agent,
        "major": str(profile.browser_major),
        "full": profile.browser_full_version,
        "platform": profile.sec_ch_ua_platform.strip('"') or profile.platform_os,
        "arch": profile.architecture,
        "bitness": profile.bitness,
        "mobile": "?1" if profile.mobile else "?0",
        "platform_version": profile.platform_version,
        "sec_ch_ua": profile.sec_ch_ua,
        "sec_ch_ua_full_version_list": headers.get(
            "sec-ch-ua-full-version-list", profile.sec_ch_ua
        ),
        "accept_language": profile.locale,
        "oai_language": profile.language,
        "tls_impersonate": profile.tls_impersonate,
        "timezone": profile.timezone_id,
        "timezone_offset_min": str(profile.timezone_offset_min),
        "resolution": profile.resolution,
        "navigator_platform": "MacIntel" if profile.platform_os == "macOS" else "Win32",
        "region": profile.region,
        "summary": profile_summary(profile),
        "fingerprint_id": _profile_id(
            profile,
            _text(device_id) or "profile-only",
        ),
    }


def resolve_sticky_profile_dict(
    email: str,
    *,
    region: str = "US",
    sticky: bool = True,
) -> tuple[dict[str, str], str]:
    """Resolve one sticky ``(extractor_profile_dict, device_id)`` by email.

    Shared across protocol login, MFA, RT/device auth, and security flows.
    Returns ``({}, "")`` safely when ``email`` is empty or resolution fails.
    """
    clean_email = _text(email)
    if not clean_email:
        return {}, ""
    try:
        profile, did = resolve_sticky_fingerprint(
            email=clean_email,
            region=region,
            sticky=sticky,
        )
        return extractor_profile(profile, did), str(did or "")
    except Exception:
        return {}, ""


def load_account_stripe_identity(account_id: str) -> dict[str, str]:
    """Load 1-to-1 persisted Stripe device tokens (guid / muid / m_cookie) for a single account."""
    raw = _text(account_id)
    if not raw:
        return {}
    key = _account_key(raw)
    with _db_lock():
        _ensure_db_initialized()
        conn = _connect_db()
        try:
            row = conn.execute(
                "SELECT guid, muid, m_cookie FROM account_stripe_identities WHERE account_key = ?",
                (key,),
            ).fetchone()
        finally:
            conn.close()
    if not row:
        return {}
    out: dict[str, str] = {}
    if _text(row[0]):
        out["guid"] = _text(row[0])
    if _text(row[1]):
        out["muid"] = _text(row[1])
    if _text(row[2]):
        out["m_cookie"] = _text(row[2])
    return out


def save_account_stripe_identity(
    account_id: str,
    *,
    guid: str = "",
    muid: str = "",
    m_cookie: str = "",
) -> None:
    """Persist 1-to-1 Stripe device tokens for a single account across retries."""
    raw = _text(account_id)
    if not raw:
        return
    clean_guid = _text(guid)[:128]
    clean_muid = _text(muid)[:128]
    clean_mc = _text(m_cookie)[:1024]
    if not (clean_guid or clean_muid or clean_mc):
        return
    key = _account_key(raw)
    now_iso = datetime.now(timezone.utc).isoformat()
    with _db_lock():
        _ensure_db_initialized()
        conn = _connect_db()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT guid, muid, m_cookie FROM account_stripe_identities WHERE account_key = ?",
                (key,),
            ).fetchone()
            next_guid = clean_guid or (_text(existing[0]) if existing else "")
            next_muid = clean_muid or (_text(existing[1]) if existing else "")
            next_mc = clean_mc or (_text(existing[2]) if existing else "")
            conn.execute(
                """
                INSERT INTO account_stripe_identities (account_key, guid, muid, m_cookie, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account_key) DO UPDATE SET
                    guid = excluded.guid,
                    muid = excluded.muid,
                    m_cookie = excluded.m_cookie,
                    updated_at = excluded.updated_at
                """,
                (key, next_guid, next_muid, next_mc, now_iso),
            )
            conn.execute("COMMIT")
        except BaseException:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()


def _keys_for_emails(emails: Iterable[str]) -> set[str]:
    """Expand email addresses into all canonical hashed keys used by fingerprint & stripe tables."""
    keys: set[str] = set()
    for item in emails:
        raw = _text(item)
        if not raw:
            continue
        lower = raw.lower()
        if lower.startswith("email:"):
            keys.add(_account_key(lower))
            bare = lower[len("email:") :].strip()
            if bare:
                keys.add(_account_key(bare))
        else:
            ekey = email_fingerprint_key(lower)
            if ekey:
                keys.add(_account_key(ekey))
            keys.add(_account_key(lower))
            if raw != lower:
                keys.add(_account_key(raw))
    return keys


def _delete_keys_batched(conn: sqlite3.Connection, table: str, keys: list[str]) -> int:
    deleted = 0
    for i in range(0, len(keys), 500):
        chunk = keys[i : i + 500]
        placeholders = ",".join("?" for _ in chunk)
        cur = conn.execute(
            f"DELETE FROM {table} WHERE account_key IN ({placeholders})",
            tuple(chunk),
        )
        deleted += int(cur.rowcount or 0)
    return deleted


def delete_account_fingerprints(emails: Iterable[str]) -> int:
    """Delete persisted fingerprints and Stripe identities for the given account emails.

    Also removes any linked ``account_id`` alias rows sharing the same ``device_id``.
    Returns total rows deleted across ``account_fingerprints`` and ``account_stripe_identities``.
    """
    target_keys = _keys_for_emails(emails)
    if not target_keys or not DB_STORE_PATH.is_file():
        return 0
    with _db_lock():
        _ensure_db_initialized()
        conn = _connect_db()
        removed_keys: set[str] = set(target_keys)
        try:
            conn.execute("BEGIN IMMEDIATE")
            key_list = sorted(target_keys)
            matched_device_ids: set[str] = set()
            for i in range(0, len(key_list), 500):
                chunk = key_list[i : i + 500]
                placeholders = ",".join("?" for _ in chunk)
                for (did,) in conn.execute(
                    f"SELECT device_id FROM account_fingerprints WHERE account_key IN ({placeholders})",
                    tuple(chunk),
                ).fetchall():
                    clean_did = _text(did)
                    if clean_did:
                        matched_device_ids.add(clean_did)
            if matched_device_ids:
                did_list = sorted(matched_device_ids)
                for i in range(0, len(did_list), 500):
                    chunk = did_list[i : i + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    for (alias_key,) in conn.execute(
                        f"SELECT account_key FROM account_fingerprints WHERE device_id IN ({placeholders})",
                        tuple(chunk),
                    ).fetchall():
                        if alias_key:
                            removed_keys.add(str(alias_key))
            all_keys = sorted(removed_keys)
            deleted_fp = _delete_keys_batched(conn, "account_fingerprints", all_keys)
            deleted_stripe = _delete_keys_batched(conn, "account_stripe_identities", all_keys)
            conn.execute("COMMIT")
        except BaseException:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()
        for k in removed_keys:
            _MEM_CACHE.pop(k, None)
        return deleted_fp + deleted_stripe


def prune_orphan_fingerprints(
    valid_emails: set[str],
    *,
    valid_account_ids: Iterable[str] | None = None,
) -> int:
    """Prune orphan rows from ``account_fingerprints`` and ``account_stripe_identities``.

    Safely returns ``0`` without deleting anything when ``valid_emails`` is empty
    (protecting against accidental wipes when the caller's accounts table is empty).
    Preserves ``account_id`` alias rows linked via ``device_id`` to any valid email.
    """
    if not valid_emails:
        return 0
    keep_keys = _keys_for_emails(valid_emails)
    if not keep_keys or not DB_STORE_PATH.is_file():
        return 0
    if valid_account_ids is not None:
        for aid in valid_account_ids:
            clean_aid = _text(aid)
            if clean_aid:
                keep_keys.add(_account_key(clean_aid))
                keep_keys.add(_account_key(clean_aid.lower()))

    with _db_lock():
        _ensure_db_initialized()
        conn = _connect_db()
        orphan_fp_keys: list[str] = []
        orphan_stripe_keys: list[str] = []
        try:
            conn.execute("BEGIN IMMEDIATE")
            fp_rows = conn.execute(
                "SELECT account_key, device_id FROM account_fingerprints"
            ).fetchall()
            keep_device_ids = {
                _text(did)
                for ak, did in fp_rows
                if str(ak) in keep_keys and _text(did)
            }
            for ak, did in fp_rows:
                ak_str = str(ak)
                if ak_str in keep_keys:
                    continue
                if _text(did) and _text(did) in keep_device_ids:
                    keep_keys.add(ak_str)
                    continue
                orphan_fp_keys.append(ak_str)

            stripe_rows = conn.execute(
                "SELECT account_key FROM account_stripe_identities"
            ).fetchall()
            for (ak,) in stripe_rows:
                ak_str = str(ak)
                if ak_str not in keep_keys:
                    orphan_stripe_keys.append(ak_str)

            deleted_fp = _delete_keys_batched(conn, "account_fingerprints", orphan_fp_keys)
            deleted_stripe = _delete_keys_batched(conn, "account_stripe_identities", orphan_stripe_keys)
            conn.execute("COMMIT")
        except BaseException:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()
        for k in orphan_fp_keys:
            _MEM_CACHE.pop(k, None)
        return deleted_fp + deleted_stripe


atexit.register(close_db_connections)
