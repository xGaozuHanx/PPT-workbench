"""Lightweight read-only business health & quota monitor (Option A: dashboard + scheduled scans, zero auto-delete/regroup)."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any

from workbench.storage import AccountsRepo, SettingsRepo, WorkbenchDB

from .engine import TaskEngine
from .event_bus import EventBus

_META_STATE_KEY = "business_monitor_state_v1"
_VALID_ACCOUNT_TYPES: frozenset[str] = frozenset({"free", "plus", "team", "pro"})


def _iso_from_ts(ts: float) -> str:
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def _clean_str_list(raw: Any, *, lower: bool = False, allowed: frozenset[str] | None = None) -> list[str]:
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(item or "").strip() for item in raw if str(item or "").strip()]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        norm = item.lower() if lower else item
        if allowed is not None and norm not in allowed:
            continue
        key = norm.lower()
        if key not in seen:
            seen.add(key)
            out.append(norm)
    return out


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text or text == "{}":
        return {}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _extract_quota_metrics(quota: dict[str, Any], now_ts: float, low_threshold: float) -> dict[str, Any]:
    if not quota:
        return {
            "checked": False,
            "allowed": True,
            "limit_reached": False,
            "summary_text": "",
            "checked_at": "",
            "primary_label": "",
            "primary_remaining_pct": None,
            "secondary_label": "",
            "secondary_remaining_pct": None,
            "min_remaining_pct": None,
            "reset_at": 0,
            "reset_in_seconds": 0,
            "bucket": "unchecked",
        }
    primary = quota.get("primary_window") if isinstance(quota.get("primary_window"), dict) else None
    secondary = quota.get("secondary_window") if isinstance(quota.get("secondary_window"), dict) else None

    def _rem(win: dict[str, Any] | None) -> float | None:
        if not isinstance(win, dict):
            return None
        if win.get("remaining_percent") is not None:
            try:
                return max(0.0, min(100.0, float(win["remaining_percent"])))
            except (TypeError, ValueError):
                return None
        if win.get("used_percent") is not None:
            try:
                return max(0.0, min(100.0, round(100.0 - float(win["used_percent"]), 1)))
            except (TypeError, ValueError):
                return None
        return None

    p_rem = _rem(primary)
    s_rem = _rem(secondary)
    rems = [x for x in (p_rem, s_rem) if x is not None]
    min_rem = min(rems) if rems else None

    allowed = bool(quota.get("allowed", True))
    limit_reached = bool(quota.get("limit_reached", False)) or not allowed

    reset_candidates: list[int] = []
    for win in (primary, secondary):
        if isinstance(win, dict):
            try:
                ra = int(win.get("reset_at") or 0)
            except (TypeError, ValueError):
                ra = 0
            if ra > 0:
                reset_candidates.append(ra)
    reset_at = min(reset_candidates) if reset_candidates else 0
    reset_in = max(0, int(reset_at - now_ts)) if reset_at > 0 else 0

    if limit_reached or (min_rem is not None and min_rem <= 0.0):
        bucket = "limited"
    elif min_rem is not None and min_rem < low_threshold:
        bucket = "low"
    elif min_rem is not None and min_rem < 50.0:
        bucket = "medium"
    else:
        bucket = "healthy"

    return {
        "checked": True,
        "allowed": allowed,
        "limit_reached": limit_reached,
        "summary_text": str(quota.get("summary_text") or ""),
        "checked_at": str(quota.get("checked_at") or ""),
        "primary_label": str((primary or {}).get("label") or ""),
        "primary_remaining_pct": p_rem,
        "secondary_label": str((secondary or {}).get("label") or ""),
        "secondary_remaining_pct": s_rem,
        "min_remaining_pct": min_rem,
        "reset_at": reset_at,
        "reset_in_seconds": reset_in,
        "bucket": bucket,
    }


class BusinessMonitorKeeper:
    """Background read-only scheduler and dashboard aggregator for quota monitoring & account liveness."""

    def __init__(
        self,
        db: WorkbenchDB,
        accounts: AccountsRepo,
        settings: SettingsRepo,
        engine: TaskEngine,
        bus: EventBus,
        *,
        poll_interval_seconds: float = 30.0,
        enable_delay_seconds: float = 15.0,
        startup_delay_seconds: float = 120.0,
    ) -> None:
        self.db = db
        self.accounts = accounts
        self.settings = settings
        self.engine = engine
        self.bus = bus
        self._poll_seconds = max(0.2, float(poll_interval_seconds or 30.0))
        self._enable_delay_seconds = max(0.1, float(enable_delay_seconds))
        self._startup_delay_seconds = max(0.1, float(startup_delay_seconds))
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._submitting: dict[str, bool] = {"quota": False, "liveness": False}
        self._state: dict[str, dict[str, Any]] = {
            "quota": {
                "last_run_ts": 0.0,
                "next_run_ts": 0.0,
                "last_task_id": "",
                "last_candidate_count": 0,
                "last_summary": "",
            },
            "liveness": {
                "last_run_ts": 0.0,
                "next_run_ts": 0.0,
                "last_task_id": "",
                "last_candidate_count": 0,
                "last_summary": "",
            },
        }
        self._load_persisted_state()

    def _close_thread_db(self) -> None:
        closer = getattr(self.db, "close_current_thread", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass

    def _load_persisted_state(self) -> None:
        try:
            raw = self.db.get_meta(_META_STATE_KEY, "")
            if not raw:
                return
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                return
            with self._lock:
                for kind in ("quota", "liveness"):
                    saved = parsed.get(kind)
                    if not isinstance(saved, dict):
                        continue
                    st = self._state[kind]
                    st["last_run_ts"] = float(saved.get("last_run_ts") or 0.0)
                    st["last_task_id"] = str(saved.get("last_task_id") or "")
                    st["last_candidate_count"] = int(saved.get("last_candidate_count") or 0)
                    st["last_summary"] = str(saved.get("last_summary") or "")
        except Exception:
            pass

    def _persist_state(self) -> None:
        with self._lock:
            payload = {
                kind: {
                    "last_run_ts": float(st.get("last_run_ts") or 0.0),
                    "last_task_id": str(st.get("last_task_id") or ""),
                    "last_candidate_count": int(st.get("last_candidate_count") or 0),
                    "last_summary": str(st.get("last_summary") or ""),
                }
                for kind, st in self._state.items()
            }
        try:
            self.db.set_meta(_META_STATE_KEY, json.dumps(payload, ensure_ascii=False))
        except Exception:
            pass

    def read_config(self) -> dict[str, Any]:
        s = self.settings.get_all()
        try:
            quota_interval_min = max(10, min(1440, int(s.get("monitor_quota_interval_minutes") or 60)))
        except (TypeError, ValueError):
            quota_interval_min = 60
        try:
            quota_conc = max(1, min(6, int(s.get("monitor_quota_concurrency") or 3)))
        except (TypeError, ValueError):
            quota_conc = 3
        try:
            low_pct = max(5, min(50, int(s.get("monitor_quota_low_threshold_pct") or 20)))
        except (TypeError, ValueError):
            low_pct = 20
        try:
            live_interval_h = max(1.0, min(168.0, float(s.get("monitor_liveness_interval_hours") or 12.0)))
        except (TypeError, ValueError):
            live_interval_h = 12.0
        try:
            live_conc = max(1, min(8, int(s.get("monitor_liveness_concurrency") or 4)))
        except (TypeError, ValueError):
            live_conc = 4

        raw_quota_types = s.get("monitor_quota_account_types")
        quota_types = (
            _clean_str_list(raw_quota_types, lower=True, allowed=_VALID_ACCOUNT_TYPES)
            if raw_quota_types is not None
            else ["plus", "team", "pro"]
        )
        live_types = _clean_str_list(
            s.get("monitor_liveness_account_types"),
            lower=True,
            allowed=_VALID_ACCOUNT_TYPES,
        )

        return {
            "quota": {
                "enabled": bool(s.get("monitor_quota_enabled", False)),
                "interval_minutes": quota_interval_min,
                "groups": _clean_str_list(s.get("monitor_quota_groups")),
                "account_types": quota_types,
                "concurrency": quota_conc,
                "smart_reset_recheck": bool(s.get("monitor_quota_smart_reset_recheck", True)),
                "low_threshold_pct": low_pct,
                "use_proxy_pool": bool(s.get("auto_use_proxy_pool", False)),
            },
            "liveness": {
                "enabled": bool(s.get("monitor_liveness_enabled", False)),
                "interval_hours": live_interval_h,
                "groups": _clean_str_list(s.get("monitor_liveness_groups")),
                "account_types": live_types,
                "concurrency": live_conc,
                "only_with_session": bool(s.get("monitor_liveness_only_with_session", True)),
                "use_proxy_pool": bool(s.get("auto_use_proxy_pool", False)),
            },
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate & save business monitor settings into SettingsRepo, then reschedule."""
        if not isinstance(patch, dict):
            return self.read_config()
        to_save: dict[str, Any] = {}
        q = patch.get("quota") if isinstance(patch.get("quota"), dict) else patch
        l = patch.get("liveness") if isinstance(patch.get("liveness"), dict) else patch

        if "enabled" in q and isinstance(patch.get("quota"), dict):
            to_save["monitor_quota_enabled"] = bool(q["enabled"])
        elif "monitor_quota_enabled" in patch:
            to_save["monitor_quota_enabled"] = bool(patch["monitor_quota_enabled"])

        if "interval_minutes" in q and isinstance(patch.get("quota"), dict):
            to_save["monitor_quota_interval_minutes"] = max(10, min(1440, int(q["interval_minutes"] or 60)))
        elif "monitor_quota_interval_minutes" in patch:
            to_save["monitor_quota_interval_minutes"] = max(10, min(1440, int(patch["monitor_quota_interval_minutes"] or 60)))

        if "groups" in q and isinstance(patch.get("quota"), dict):
            to_save["monitor_quota_groups"] = _clean_str_list(q["groups"])
        elif "monitor_quota_groups" in patch:
            to_save["monitor_quota_groups"] = _clean_str_list(patch["monitor_quota_groups"])

        if "account_types" in q and isinstance(patch.get("quota"), dict):
            to_save["monitor_quota_account_types"] = _clean_str_list(
                q["account_types"], lower=True, allowed=_VALID_ACCOUNT_TYPES
            )
        elif "monitor_quota_account_types" in patch:
            to_save["monitor_quota_account_types"] = _clean_str_list(
                patch["monitor_quota_account_types"], lower=True, allowed=_VALID_ACCOUNT_TYPES
            )

        if "concurrency" in q and isinstance(patch.get("quota"), dict):
            to_save["monitor_quota_concurrency"] = max(1, min(6, int(q["concurrency"] or 3)))
        elif "monitor_quota_concurrency" in patch:
            to_save["monitor_quota_concurrency"] = max(1, min(6, int(patch["monitor_quota_concurrency"] or 3)))

        if "smart_reset_recheck" in q and isinstance(patch.get("quota"), dict):
            to_save["monitor_quota_smart_reset_recheck"] = bool(q["smart_reset_recheck"])
        elif "monitor_quota_smart_reset_recheck" in patch:
            to_save["monitor_quota_smart_reset_recheck"] = bool(patch["monitor_quota_smart_reset_recheck"])

        if "low_threshold_pct" in q and isinstance(patch.get("quota"), dict):
            to_save["monitor_quota_low_threshold_pct"] = max(5, min(50, int(q["low_threshold_pct"] or 20)))
        elif "monitor_quota_low_threshold_pct" in patch:
            to_save["monitor_quota_low_threshold_pct"] = max(5, min(50, int(patch["monitor_quota_low_threshold_pct"] or 20)))

        if "enabled" in l and isinstance(patch.get("liveness"), dict):
            to_save["monitor_liveness_enabled"] = bool(l["enabled"])
        elif "monitor_liveness_enabled" in patch:
            to_save["monitor_liveness_enabled"] = bool(patch["monitor_liveness_enabled"])

        if "interval_hours" in l and isinstance(patch.get("liveness"), dict):
            to_save["monitor_liveness_interval_hours"] = max(1.0, min(168.0, float(l["interval_hours"] or 12.0)))
        elif "monitor_liveness_interval_hours" in patch:
            to_save["monitor_liveness_interval_hours"] = max(
                1.0, min(168.0, float(patch["monitor_liveness_interval_hours"] or 12.0))
            )

        if "groups" in l and isinstance(patch.get("liveness"), dict):
            to_save["monitor_liveness_groups"] = _clean_str_list(l["groups"])
        elif "monitor_liveness_groups" in patch:
            to_save["monitor_liveness_groups"] = _clean_str_list(patch["monitor_liveness_groups"])

        if "account_types" in l and isinstance(patch.get("liveness"), dict):
            to_save["monitor_liveness_account_types"] = _clean_str_list(
                l["account_types"], lower=True, allowed=_VALID_ACCOUNT_TYPES
            )
        elif "monitor_liveness_account_types" in patch:
            to_save["monitor_liveness_account_types"] = _clean_str_list(
                patch["monitor_liveness_account_types"], lower=True, allowed=_VALID_ACCOUNT_TYPES
            )

        if "concurrency" in l and isinstance(patch.get("liveness"), dict):
            to_save["monitor_liveness_concurrency"] = max(1, min(8, int(l["concurrency"] or 4)))
        elif "monitor_liveness_concurrency" in patch:
            to_save["monitor_liveness_concurrency"] = max(1, min(8, int(patch["monitor_liveness_concurrency"] or 4)))

        if "only_with_session" in l and isinstance(patch.get("liveness"), dict):
            to_save["monitor_liveness_only_with_session"] = bool(l["only_with_session"])
        elif "monitor_liveness_only_with_session" in patch:
            to_save["monitor_liveness_only_with_session"] = bool(patch["monitor_liveness_only_with_session"])

        if to_save:
            self.settings.set_many(to_save)
            self.bus.emit_log(f"[业务监控] 已更新 {len(to_save)} 项业务监控巡检配置")
            self.notify_config_changed()
        return self.read_config()

    def notify_config_changed(self) -> None:
        cfg = self.read_config()
        now = time.time()
        with self._lock:
            for kind in ("quota", "liveness"):
                st = self._state[kind]
                if not cfg[kind]["enabled"]:
                    st["next_run_ts"] = 0.0
                elif st["next_run_ts"] <= 0:
                    st["next_run_ts"] = now + self._enable_delay_seconds
        self._wake_event.set()

    def _query_raw_rows(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT
                    a.email,
                    a.group_name,
                    a.account_type,
                    a.status,
                    a.last_activity,
                    a.openai_rt,
                    COALESCE(s.access_token, '') AS access_token,
                    COALESCE(s.storage_state_json, '') AS storage_state_json,
                    COALESCE(s.liveness_status, '') AS liveness_status,
                    COALESCE(s.quota_json, '{}') AS quota_json,
                    COALESCE(s.plan_exp, 0) AS plan_exp,
                    COALESCE(s.plan_expires_at, '') AS plan_expires_at,
                    COALESCE(s.has_session, 0) AS has_session
                FROM accounts a
                LEFT JOIN account_sessions s ON a.email = s.email
                ORDER BY a.updated_at DESC, a.email ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def find_quota_candidates(
        self,
        *,
        groups: list[str] | None = None,
        account_types: list[str] | None = None,
        smart_reset_only_due: bool = False,
        respect_smart_reset: bool = True,
    ) -> tuple[list[str], int, int]:
        """Return ``(candidate_emails, matched_total, skipped_waiting_reset)`` for quota scans."""
        cfg = self.read_config()["quota"]
        eff_groups = set(groups if groups is not None else cfg["groups"])
        eff_types = {t.lower() for t in (account_types if account_types is not None else cfg["account_types"])}
        now_ts = time.time()
        low_pct = float(cfg["low_threshold_pct"])

        matched_total = 0
        skipped_waiting = 0
        candidates: list[str] = []

        for r in self._query_raw_rows():
            grp = str(r.get("group_name") or "未分组")
            atype = str(r.get("account_type") or "free").strip().lower()
            if eff_groups and grp not in eff_groups:
                continue
            if eff_types and atype not in eff_types:
                continue
            has_cred = bool(
                str(r.get("access_token") or "").strip()
                or str(r.get("openai_rt") or "").strip().startswith(("rt_", "rt."))
            )
            if not has_cred:
                continue
            liveness = str(r.get("liveness_status") or "").strip().lower()
            if liveness == "deactivated":
                continue

            matched_total += 1
            qm = _extract_quota_metrics(_safe_json_dict(r.get("quota_json")), now_ts, low_pct)
            if smart_reset_only_due:
                if qm["limit_reached"] and qm["reset_at"] > 0 and now_ts >= qm["reset_at"] + 30:
                    candidates.append(str(r["email"]))
                continue

            if respect_smart_reset and qm["limit_reached"] and qm["reset_at"] > 0 and now_ts < qm["reset_at"]:
                skipped_waiting += 1
                continue
            candidates.append(str(r["email"]))

        return candidates, matched_total, skipped_waiting

    def find_liveness_candidates(
        self,
        *,
        groups: list[str] | None = None,
        account_types: list[str] | None = None,
        only_with_session: bool | None = None,
    ) -> tuple[list[str], int]:
        """Return ``(candidate_emails, matched_total)`` for read-only liveness scans."""
        cfg = self.read_config()["liveness"]
        eff_groups = set(groups if groups is not None else cfg["groups"])
        eff_types = {t.lower() for t in (account_types if account_types is not None else cfg["account_types"])}
        require_sess = cfg["only_with_session"] if only_with_session is None else bool(only_with_session)

        matched_total = 0
        candidates: list[str] = []
        for r in self._query_raw_rows():
            grp = str(r.get("group_name") or "未分组")
            atype = str(r.get("account_type") or "free").strip().lower()
            if eff_groups and grp not in eff_groups:
                continue
            if eff_types and atype not in eff_types:
                continue
            matched_total += 1
            if require_sess:
                has_sess = bool(
                    str(r.get("access_token") or "").strip()
                    or str(r.get("storage_state_json") or "").strip()
                    or str(r.get("openai_rt") or "").strip().startswith(("rt_", "rt."))
                )
                if not has_sess:
                    continue
            candidates.append(str(r["email"]))
        return candidates, matched_total

    def run_once(
        self,
        kind: str,
        *,
        force: bool = False,
        groups: list[str] | None = None,
        account_types: list[str] | None = None,
        smart_reset_only_due: bool = False,
    ) -> dict[str, Any]:
        norm = str(kind or "").strip().lower()
        if norm not in ("quota", "liveness"):
            raise ValueError(f"不支持的监控类型: {kind}")

        task_kind = "quota_check" if norm == "quota" else "liveness"
        label = "额度监控" if norm == "quota" else "账号测活巡检"
        cfg_all = self.read_config()
        cfg = cfg_all[norm]
        now = time.time()

        if not force and not cfg["enabled"]:
            return {
                "ok": True,
                "triggered": False,
                "kind": norm,
                "task_id": "",
                "candidate_count": 0,
                "message": f"{label}未开启",
            }

        with self._lock:
            if self._submitting[norm]:
                return {
                    "ok": True,
                    "triggered": False,
                    "kind": norm,
                    "task_id": str(self._state[norm]["last_task_id"] or ""),
                    "candidate_count": 0,
                    "message": f"已有{label}提交中，跳过重复触发",
                }
            active_ids = [tid for tid in self.engine.active_task_ids() if tid.startswith(f"{task_kind}-")]
            if active_ids:
                return {
                    "ok": True,
                    "triggered": False,
                    "kind": norm,
                    "task_id": active_ids[0],
                    "candidate_count": 0,
                    "message": f"已有{label}任务运行中（{active_ids[0]}），跳过本轮",
                }
            self._submitting[norm] = True

        try:
            skipped_waiting = 0
            if norm == "quota":
                emails, matched_total, skipped_waiting = self.find_quota_candidates(
                    groups=groups,
                    account_types=account_types,
                    smart_reset_only_due=smart_reset_only_due,
                    respect_smart_reset=bool(cfg["smart_reset_recheck"]) and not force,
                )
                next_interval_sec = float(cfg["interval_minutes"]) * 60.0
                task_cfg = {
                    "concurrency": int(cfg["concurrency"]),
                    "auto_relogin": False,
                    "auto_delete_deactivated": False,
                    "use_rt_refresh": True,
                    "use_proxy_pool": bool(cfg["use_proxy_pool"]),
                    "source": "business_monitor_quota",
                }
            else:
                emails, matched_total = self.find_liveness_candidates(
                    groups=groups,
                    account_types=account_types,
                )
                next_interval_sec = float(cfg["interval_hours"]) * 3600.0
                task_cfg = {
                    "concurrency": int(cfg["concurrency"]),
                    "auto_relogin": False,
                    "auto_delete_deactivated": False,
                    "detect_plan": True,
                    "use_rt_refresh": True,
                    "use_proxy_pool": bool(cfg["use_proxy_pool"]),
                    "source": "business_monitor_liveness",
                }

            no_emails_msg = ""
            with self._lock:
                st = self._state[norm]
                if not smart_reset_only_due:
                    st["last_run_ts"] = now
                    st["next_run_ts"] = (now + next_interval_sec) if cfg["enabled"] else 0.0
                st["last_candidate_count"] = len(emails)

                if not emails:
                    skip_note = f"（已跳过 {skipped_waiting} 个未到重置时间的限流号）" if skipped_waiting else ""
                    no_emails_msg = f"{label}完成：范围内 {matched_total} 个账号，当前无需查询{skip_note}"
                    if not smart_reset_only_due:
                        st["last_summary"] = no_emails_msg
            if not emails:
                self._persist_state()
                return {
                    "ok": True,
                    "triggered": False,
                    "kind": norm,
                    "task_id": "",
                    "candidate_count": 0,
                    "message": no_emails_msg,
                }

            task = self.engine.submit_task(task_kind, emails, config=task_cfg)
            tid = str(task.get("task_id") or "")
            tag = "限流到期自动复检" if smart_reset_only_due else label
            skip_note = f"，跳过 {skipped_waiting} 个冷却限流号" if skipped_waiting else ""
            msg = f"已提交{tag}任务 {tid}（{len(emails)}/{matched_total} 个账号，只读不删号{skip_note}）"
            with self._lock:
                st = self._state[norm]
                st["last_task_id"] = tid
                st["last_summary"] = msg
                if smart_reset_only_due:
                    st["last_run_ts"] = now
            self._persist_state()
            self.bus.emit_log(f"[业务监控] {msg}")
            return {
                "ok": True,
                "triggered": True,
                "kind": norm,
                "task_id": tid,
                "candidate_count": len(emails),
                "message": msg,
            }
        finally:
            with self._lock:
                self._submitting[norm] = False

    def get_status(self) -> dict[str, Any]:
        cfg = self.read_config()
        running_thread = bool(self._thread is not None and self._thread.is_alive())
        with self._lock:
            out: dict[str, Any] = {"running": running_thread}
            for kind in ("quota", "liveness"):
                st = self._state[kind]
                next_ts = st["next_run_ts"] if cfg[kind]["enabled"] else 0.0
                out[kind] = {
                    "enabled": cfg[kind]["enabled"],
                    "last_run_at": _iso_from_ts(st["last_run_ts"]),
                    "next_run_at": _iso_from_ts(next_ts),
                    "last_task_id": st["last_task_id"],
                    "last_candidate_count": st["last_candidate_count"],
                    "last_summary": st["last_summary"],
                }
            return out

    def get_dashboard(
        self,
        *,
        group: str = "",
        account_type: str = "",
        filter_mode: str = "all",
        search: str = "",
        limit: int = 200,
    ) -> dict[str, Any]:
        """Build lightweight business health & quota overview + filtered account rows."""
        cfg = self.read_config()
        low_pct = float(cfg["quota"]["low_threshold_pct"])
        now_ts = time.time()
        exp_7d_cutoff = int(now_ts + 7 * 86400)

        rows = self._query_raw_rows()
        req_group = str(group or "").strip()
        req_type = str(account_type or "").strip().lower()
        req_mode = str(filter_mode or "all").strip().lower()
        req_search = str(search or "").strip().lower()
        cap = max(1, min(1000, int(limit or 200)))

        # Aggregate summary over scope (respecting group & account_type filter)
        live_summary = {
            "total": 0,
            "checked": 0,
            "unchecked": 0,
            "available": 0,
            "session_expired": 0,
            "deactivated": 0,
            "other_error": 0,
            "alive_rate_pct": 0.0,
            "with_rt": 0,
            "expiring_7d": 0,
        }
        quota_summary = {
            "checked": 0,
            "unchecked": 0,
            "healthy": 0,
            "medium": 0,
            "low": 0,
            "limited": 0,
            "reset_due_count": 0,
            "next_reset_at": 0,
            "next_reset_in_seconds": 0,
            "low_threshold_pct": int(low_pct),
        }
        group_map: dict[str, dict[str, Any]] = {}
        items: list[dict[str, Any]] = []
        next_reset_candidates: list[int] = []

        for r in rows:
            grp = str(r.get("group_name") or "未分组")
            atype = str(r.get("account_type") or "free").strip().lower()
            email = str(r.get("email") or "")
            liveness = str(r.get("liveness_status") or "").strip().lower()
            has_rt = str(r.get("openai_rt") or "").strip().startswith(("rt_", "rt."))
            has_session = bool(r.get("has_session") or str(r.get("access_token") or "").strip())
            plan_exp = int(r.get("plan_exp") or 0)
            expiring_soon = plan_exp > 0 and now_ts < plan_exp <= exp_7d_cutoff

            qm = _extract_quota_metrics(_safe_json_dict(r.get("quota_json")), now_ts, low_pct)

            # Always populate full group stats for filter chips
            g_entry = group_map.setdefault(
                grp,
                {"group": grp, "total": 0, "available": 0, "limited": 0, "low_quota": 0, "deactivated": 0},
            )
            g_entry["total"] += 1
            if liveness == "available":
                g_entry["available"] += 1
            elif liveness == "deactivated":
                g_entry["deactivated"] += 1
            if qm["bucket"] == "limited":
                g_entry["limited"] += 1
            elif qm["bucket"] == "low":
                g_entry["low_quota"] += 1

            if req_group and grp != req_group:
                continue
            if req_type and atype != req_type:
                continue

            live_summary["total"] += 1
            if has_rt:
                live_summary["with_rt"] += 1
            if expiring_soon:
                live_summary["expiring_7d"] += 1

            if not liveness:
                live_summary["unchecked"] += 1
            else:
                live_summary["checked"] += 1
                if liveness == "available":
                    live_summary["available"] += 1
                elif liveness in ("session_expired", "expired_or_invalid"):
                    live_summary["session_expired"] += 1
                elif liveness == "deactivated":
                    live_summary["deactivated"] += 1
                else:
                    live_summary["other_error"] += 1

            if not qm["checked"]:
                quota_summary["unchecked"] += 1
            else:
                quota_summary["checked"] += 1
                quota_summary[qm["bucket"]] += 1
                if qm["limit_reached"] and qm["reset_at"] > 0:
                    if now_ts >= qm["reset_at"]:
                        quota_summary["reset_due_count"] += 1
                    else:
                        next_reset_candidates.append(qm["reset_at"])

            # Filter row for detail table
            if req_search:
                hay = f"{email} {grp} {atype} {r.get('status') or ''} {qm['summary_text']}".lower()
                if req_search not in hay:
                    continue
            if req_mode == "available" and not (
                liveness == "available" or (qm["checked"] and qm["bucket"] in ("healthy", "medium"))
            ):
                continue
            if req_mode == "low_quota" and qm["bucket"] != "low":
                continue
            if req_mode == "limited" and qm["bucket"] != "limited":
                continue
            if req_mode == "expired_or_dead" and liveness not in (
                "session_expired",
                "expired_or_invalid",
                "deactivated",
                "inconclusive",
            ):
                continue
            if req_mode == "expiring_soon" and not expiring_soon:
                continue

            items.append(
                {
                    "email": email,
                    "group": grp,
                    "account_type": atype,
                    "status": str(r.get("status") or ""),
                    "last_activity": str(r.get("last_activity") or ""),
                    "liveness_status": liveness,
                    "has_session": has_session,
                    "has_rt": has_rt,
                    "plan_exp": plan_exp,
                    "plan_expires_at": str(r.get("plan_expires_at") or ""),
                    "expiring_soon": expiring_soon,
                    "quota_bucket": qm["bucket"],
                    "quota_summary": qm["summary_text"],
                    "quota_checked_at": qm["checked_at"],
                    "primary_label": qm["primary_label"],
                    "primary_remaining_pct": qm["primary_remaining_pct"],
                    "secondary_label": qm["secondary_label"],
                    "secondary_remaining_pct": qm["secondary_remaining_pct"],
                    "min_remaining_pct": qm["min_remaining_pct"],
                    "limit_reached": qm["limit_reached"],
                    "reset_at": qm["reset_at"],
                    "reset_in_seconds": qm["reset_in_seconds"],
                }
            )

        if live_summary["checked"] > 0:
            live_summary["alive_rate_pct"] = round(
                (live_summary["available"] / live_summary["checked"]) * 100.0, 1
            )
        if next_reset_candidates:
            nearest = min(next_reset_candidates)
            quota_summary["next_reset_at"] = nearest
            quota_summary["next_reset_in_seconds"] = max(0, int(nearest - now_ts))

        # Sort items so limited/low-quota/deactivated issues surface first when viewing "all"
        bucket_rank = {"limited": 0, "low": 1, "medium": 2, "healthy": 3, "unchecked": 4}
        items.sort(
            key=lambda it: (
                0 if it["liveness_status"] == "deactivated" else 1,
                bucket_rank.get(str(it["quota_bucket"]), 4),
                it["reset_at"] if it["reset_at"] > 0 else 9_999_999_999,
                str(it["email"]).lower(),
            )
        )

        groups_sorted = sorted(group_map.values(), key=lambda g: (-int(g["total"]), str(g["group"])))
        return {
            "liveness_summary": live_summary,
            "quota_summary": quota_summary,
            "groups": groups_sorted,
            "total_filtered": len(items),
            "items": items[:cap],
            "config": cfg,
            "status": self.get_status(),
            "generated_at": _iso_from_ts(now_ts),
        }

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            cfg = self.read_config()
            now = time.time()
            for kind in ("quota", "liveness"):
                if cfg[kind]["enabled"] and self._state[kind]["next_run_ts"] <= 0:
                    self._state[kind]["next_run_ts"] = now + self._startup_delay_seconds
            t = threading.Thread(target=self._loop, name="business-monitor-keeper", daemon=True)
            self._thread = t
            t.start()

    def _loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                wait_sec = self._poll_seconds
                now = time.time()
                with self._lock:
                    for kind in ("quota", "liveness"):
                        nxt = self._state[kind]["next_run_ts"]
                        if nxt > 0:
                            wait_sec = min(wait_sec, max(0.2, nxt - now))
                self._wake_event.wait(timeout=wait_sec)
                self._wake_event.clear()
                if self._stop_event.is_set():
                    break
                try:
                    cfg = self.read_config()
                    now = time.time()
                    for kind in ("quota", "liveness"):
                        due_full = False
                        with self._lock:
                            st = self._state[kind]
                            if not cfg[kind]["enabled"]:
                                st["next_run_ts"] = 0.0
                                continue
                            if st["next_run_ts"] <= 0:
                                st["next_run_ts"] = now + self._enable_delay_seconds
                            due_full = now >= st["next_run_ts"]
                        if due_full:
                            self.run_once(kind, force=False)
                        elif kind == "quota" and cfg["quota"]["enabled"] and cfg["quota"]["smart_reset_recheck"]:
                            # Lightweight check: if any rate-limited account passed reset_at, recheck only those
                            due_reset, _, _ = self.find_quota_candidates(smart_reset_only_due=True)
                            if due_reset:
                                self.run_once("quota", force=False, smart_reset_only_due=True)
                except Exception as exc:
                    self.bus.emit_log(f"[业务监控] 后台巡检异常: {exc}", level="warn")
        finally:
            self._close_thread_db()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
