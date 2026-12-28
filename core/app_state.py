from __future__ import annotations

import hashlib
import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path


def compact_storage_state_json(value: str) -> str:
    """Drop disposable browser experiment caches from a Playwright storage state.

    Statsig evaluation blobs are recreated by the site and can be close to a
    megabyte per account.  Authentication cookies and every non-Statsig local
    storage entry are preserved.
    """
    raw = str(value or "")
    if not raw or "statsig." not in raw:
        return raw
    try:
        state = json.loads(raw)
    except Exception:
        return raw
    if not isinstance(state, dict) or not isinstance(state.get("origins"), list):
        return raw

    changed = False
    for origin in state["origins"]:
        if not isinstance(origin, dict):
            continue
        local_storage = origin.get("localStorage")
        if not isinstance(local_storage, list):
            continue
        kept = [
            item
            for item in local_storage
            if not (
                isinstance(item, dict)
                and str(item.get("name") or "").strip().lower().startswith("statsig.")
            )
        ]
        if len(kept) != len(local_storage):
            origin["localStorage"] = kept
            changed = True
    if not changed:
        return raw
    return json.dumps(state, ensure_ascii=False, separators=(",", ":"))


class StateStore:
    def __init__(
        self,
        state_file: Path,
        *,
        data_dir: Path,
        session_dir: Path,
        schema_version: int,
        debounce_seconds: float = 1.5,
    ):
        self.state_file = state_file
        self.data_dir = data_dir
        self.session_dir = session_dir
        self.schema_version = schema_version
        self.debounce_seconds = debounce_seconds
        self.loaded_legacy = False
        self.missing_session_files = False
        self.session_compaction_needed = False
        self.embedded_session_recovery_count = 0
        self.embedded_session_cleanup_count = 0
        self.recovered_session_emails: set[str] = set()
        self.warnings: list[str] = []
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: tuple[int, dict, set[str] | None] | None = None
        self._save_thread: threading.Thread | None = None
        self._version = 0
        self._latest_written_version = 0
        self._legacy_backup_done = False

    def load(self) -> dict:
        self.loaded_legacy = False
        self.missing_session_files = False
        self.session_compaction_needed = False
        self.embedded_session_recovery_count = 0
        self.embedded_session_cleanup_count = 0
        self.recovered_session_emails = set()
        self.warnings = []
        if not self.state_file.exists():
            return {}
        data = json.loads(self.state_file.read_text(encoding="utf-8"))
        if int(data.get("schema_version") or 1) >= self.schema_version:
            data["session_results"] = self._load_split_sessions(data.get("session_results", {}))
            self._recover_embedded_account_sessions(data)
            return data
        self.loaded_legacy = True
        if not isinstance(data.get("session_results"), dict):
            data["session_results"] = {}
        self._recover_embedded_account_sessions(data)
        return data

    def _recover_embedded_account_sessions(self, data: dict) -> None:
        """Lift mistakenly embedded Session-file payloads out of account ``raw``.

        Older imports could treat a split Session file as a generic account JSON,
        leaving its browser state in ``state.json`` and outside the active Session
        index. Recovery is intentionally narrow: the wrapper email must match the
        account and the nested payload must contain actual session material.
        """

        accounts = data.get("accounts")
        sessions = data.get("session_results")
        if not isinstance(accounts, list) or not isinstance(sessions, dict):
            return
        session_keys = {str(email or "").strip().casefold() for email in sessions}
        for account in accounts:
            if not isinstance(account, dict):
                continue
            email_addr = str(account.get("email") or "").strip()
            email_key = email_addr.casefold()
            raw = str(account.get("raw") or "").strip()
            if not email_key or not raw.startswith("{"):
                continue
            try:
                wrapper = json.loads(raw)
            except Exception:
                continue
            if not isinstance(wrapper, dict) or not isinstance(wrapper.get("payload"), dict):
                continue
            wrapper_email = str(wrapper.get("email") or "").strip().casefold()
            payload = wrapper["payload"]
            if wrapper_email != email_key or not any(
                str(payload.get(key) or "").strip()
                for key in ("access_token", "session_json", "storage_state_json", "openai_rt")
            ):
                continue

            if email_key not in session_keys:
                sessions[email_addr] = dict(payload)
                session_keys.add(email_key)
                self.recovered_session_emails.add(email_addr)
                self.embedded_session_recovery_count += 1

            if account.get("client_id") and account.get("refresh_token"):
                account["raw"] = "----".join([
                    email_addr,
                    str(account.get("password") or ""),
                    str(account.get("client_id") or ""),
                    str(account.get("refresh_token") or ""),
                ])
            elif account.get("mail_api_url"):
                account["raw"] = f"{email_addr}----{account.get('mail_api_url')}"
            else:
                account["raw"] = ""
            account.pop("imported_session", None)
            self.embedded_session_cleanup_count += 1

    def save(self, snapshot: dict, dirty_session_emails: set[str] | None, flush: bool = False) -> None:
        with self._pending_lock:
            self._version += 1
            version = self._version
            merged_dirty = dirty_session_emails
            if self._pending:
                _old_version, _old_snapshot, old_dirty = self._pending
                if old_dirty is None or dirty_session_emails is None:
                    merged_dirty = None
                else:
                    merged_dirty = set(old_dirty) | set(dirty_session_emails)
            if flush:
                self._pending = None
            else:
                self._pending = (version, snapshot, merged_dirty)
                if not self._save_thread or not self._save_thread.is_alive():
                    self._save_thread = threading.Thread(target=self._save_worker, daemon=True)
                    self._save_thread.start()
                return
        self._write_if_current(version, snapshot, merged_dirty)

    def _save_worker(self) -> None:
        while True:
            time.sleep(self.debounce_seconds)
            with self._pending_lock:
                pending = self._pending
                self._pending = None
            if not pending:
                with self._pending_lock:
                    if self._pending is None:
                        self._save_thread = None
                        return
                    continue
            version, snapshot, dirty_session_emails = pending
            self._write_if_current(version, snapshot, dirty_session_emails)
            with self._pending_lock:
                if self._pending is None:
                    self._save_thread = None
                    return

    def _write_if_current(self, version: int, snapshot: dict, dirty_session_emails: set[str] | None) -> None:
        with self._write_lock:
            if version < self._latest_written_version:
                return
            self._write_snapshot(snapshot, dirty_session_emails)
            self._latest_written_version = version

    def _load_split_sessions(self, raw_index) -> dict:
        if not isinstance(raw_index, dict):
            return {}
        sessions = {}
        data_dir = self.data_dir
        pending: list[tuple[str, Path]] = []
        for email_addr, item in raw_index.items():
            email_key = str(email_addr or "").strip()
            if not email_key:
                continue
            rel_path = ""
            if isinstance(item, dict):
                rel_path = str(item.get("session_file") or "").strip()
                # Support inline session payloads embedded in snapshots even when schema_version >= 2
                if not rel_path and any(
                    k in item
                    for k in ("access_token", "session_json", "storage_state_json", "openai_rt", "paylink_url", "url")
                ):
                    sessions[email_key] = dict(item)
                    if "statsig." in str(item.get("storage_state_json") or ""):
                        self.session_compaction_needed = True
                    continue
            if not rel_path:
                rel_path = self._session_rel_path(email_key)
            relative = Path(rel_path)
            if relative.is_absolute() or relative.drive or any(part == ".." for part in relative.parts):
                self.warnings.append(f"Session 文件路径越界，已跳过: {email_key}")
                continue
            pending.append((email_key, data_dir / relative))

        def load_one(entry: tuple[str, Path]):
            email_key, session_path = entry
            try:
                payload = json.loads(session_path.read_text(encoding="utf-8"))
                if isinstance(payload, dict) and isinstance(payload.get("payload"), dict):
                    payload = payload["payload"]
                if isinstance(payload, dict):
                    storage_state_json = str(payload.get("storage_state_json") or "")
                    return email_key, payload, "statsig." in storage_state_json, ""
                return email_key, None, False, ""
            except FileNotFoundError:
                return email_key, None, False, f"Session 文件缺失，已跳过: {email_key}"
            except Exception as exc:
                return email_key, None, False, f"Session 文件读取失败，已跳过 {email_key}: {exc}"

        if len(pending) >= 64:
            workers = min(8, len(pending))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="state-session-load") as executor:
                loaded_rows = executor.map(load_one, pending)
                for email_key, payload, needs_compaction, warning in loaded_rows:
                    if warning:
                        if warning.startswith("Session 文件缺失"):
                            self.missing_session_files = True
                        self.warnings.append(warning)
                    elif isinstance(payload, dict):
                        sessions[email_key] = payload
                        self.session_compaction_needed = self.session_compaction_needed or needs_compaction
        else:
            for entry in pending:
                email_key, payload, needs_compaction, warning = load_one(entry)
                if warning:
                    if warning.startswith("Session 文件缺失"):
                        self.missing_session_files = True
                    self.warnings.append(warning)
                elif isinstance(payload, dict):
                    sessions[email_key] = payload
                    self.session_compaction_needed = self.session_compaction_needed or needs_compaction
        return sessions

    def _write_snapshot(self, snapshot: dict, dirty_session_emails: set[str] | None) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.session_dir.mkdir(parents=True, exist_ok=True)
        if self.loaded_legacy and not self._legacy_backup_done and self.state_file.exists():
            backup = self.state_file.with_name(
                f"state.backup-before-state-split-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
            )
            try:
                shutil.copy2(self.state_file, backup)
                self._legacy_backup_done = True
            except Exception:
                pass

        data = dict(snapshot)
        sessions = data.pop("session_results", {})
        if not isinstance(sessions, dict):
            sessions = {}
        dirty_all = dirty_session_emails is None
        dirty_keys = {str(email or "").strip().lower() for email in (dirty_session_emails or set()) if str(email or "").strip()}
        session_index = {}
        for email_addr, payload in sessions.items():
            email_key = str(email_addr or "").strip()
            if not email_key or not isinstance(payload, dict):
                continue
            rel_path = self._session_rel_path(email_key)
            session_path = self.data_dir / rel_path
            session_index[email_key] = {
                "session_file": rel_path,
                "has_session_json": bool(str(payload.get("session_json") or "")),
                "has_storage_state_json": bool(str(payload.get("storage_state_json") or "")),
                "payment_link_type": str(payload.get("payment_link_type") or ""),
                "updated_at": data.get("updated_at", ""),
            }
            if dirty_all or email_key.lower() in dirty_keys or not session_path.exists():
                session_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = session_path.with_suffix(".json.tmp")
                payload_for_disk = dict(payload)
                storage_state_json = str(payload_for_disk.get("storage_state_json") or "")
                if storage_state_json:
                    payload_for_disk["storage_state_json"] = compact_storage_state_json(storage_state_json)
                session_payload = {
                    "email": email_key,
                    "updated_at": data.get("updated_at", ""),
                    "payload": payload_for_disk,
                }
                tmp.write_text(json.dumps(session_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                tmp.replace(session_path)

        data["schema_version"] = self.schema_version
        data["session_results"] = session_index
        tmp = self.state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        tmp.replace(self.state_file)

    def _session_rel_path(self, email_addr: str) -> str:
        digest = hashlib.sha256(str(email_addr or "").strip().lower().encode("utf-8")).hexdigest()[:24]
        return f"sessions/{digest}.json"
