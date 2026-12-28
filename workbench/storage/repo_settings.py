"""Settings, rebind requests, phones, and payment cards repository."""
from __future__ import annotations

import json
from typing import Any

from .db import WorkbenchDB, now_iso


class SettingsRepo:
    def __init__(self, db: WorkbenchDB) -> None:
        self.db = db

    def get(self, key: str, default: Any = None) -> Any:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT value_json FROM kv_settings WHERE key = ?",
                (str(key),),
            ).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value_json"])
        except Exception:
            return default

    def set(self, key: str, value: Any) -> None:
        self.set_many({key: value})

    def set_many(self, mapping: dict[str, Any]) -> None:
        if not mapping:
            return
        ts = now_iso()
        rows = [(str(k), json.dumps(v, ensure_ascii=False), ts) for k, v in mapping.items()]
        with self.db.write_tx() as conn:
            conn.executemany(
                """
                INSERT INTO kv_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                rows,
            )

    def get_all(self) -> dict[str, Any]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT key, value_json FROM kv_settings ORDER BY key ASC").fetchall()
        out: dict[str, Any] = {}
        for r in rows:
            try:
                out[str(r["key"])] = json.loads(r["value_json"])
            except Exception:
                out[str(r["key"])] = r["value_json"]
        return out

    # ---- Rebind requests ----
    def upsert_rebind_requests(self, requests_map: dict[str, dict[str, Any]]) -> int:
        if not requests_map:
            return 0
        ts = now_iso()
        rows = [
            (str(k).strip(), json.dumps(v, ensure_ascii=False), ts)
            for k, v in requests_map.items()
            if str(k).strip() and isinstance(v, dict)
        ]
        if not rows:
            return 0
        with self.db.write_tx() as conn:
            conn.executemany(
                """
                INSERT INTO rebind_requests (old_email, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(old_email) DO UPDATE SET payload_json = excluded.payload_json, updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    def list_rebind_requests(self) -> dict[str, dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT old_email, payload_json FROM rebind_requests ORDER BY updated_at DESC").fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            try:
                val = json.loads(r["payload_json"])
                if isinstance(val, dict):
                    out[str(r["old_email"])] = val
            except Exception:
                pass
        return out

    # ---- Phones ----
    def replace_phones(self, phones: list[dict[str, Any]]) -> int:
        ts = now_iso()
        rows = [
            (str(p.get("number") or "").strip(), json.dumps(p, ensure_ascii=False), ts)
            for p in phones
            if isinstance(p, dict) and str(p.get("number") or "").strip()
        ]
        with self.db.write_tx() as conn:
            conn.execute("DELETE FROM phones")
            if rows:
                conn.executemany(
                    "INSERT INTO phones (number, payload_json, updated_at) VALUES (?, ?, ?)",
                    rows,
                )
        return len(rows)

    def list_phones(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT payload_json FROM phones ORDER BY number ASC").fetchall()
        return [json.loads(r["payload_json"]) for r in rows]

    # ---- Payment cards ----
    def replace_payment_cards(self, cards: list[dict[str, Any]]) -> int:
        ts = now_iso()
        rows = []
        for idx, c in enumerate(cards):
            if not isinstance(c, dict):
                continue
            cid = str(c.get("card") or f"card_{idx}").strip()
            rows.append((cid, json.dumps(c, ensure_ascii=False), ts))
        with self.db.write_tx() as conn:
            conn.execute("DELETE FROM payment_cards")
            if rows:
                conn.executemany(
                    "INSERT INTO payment_cards (card_id, payload_json, updated_at) VALUES (?, ?, ?)",
                    rows,
                )
        return len(rows)

    def list_payment_cards(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT payload_json FROM payment_cards ORDER BY card_id ASC").fetchall()
        return [json.loads(r["payload_json"]) for r in rows]
