from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class ChatSettings:
    chat_id: str
    organization_id: str
    organization_name: str
    timezone: str
    round_minutes: int = 0
    enabled: bool = True
    append_mode: str = "append"
    updated_by: str | None = None
    updated_at: str | None = None


@dataclass(frozen=True)
class PendingSetup:
    chat_id: str
    user_id: str
    org_id: str
    org_name: str
    auth_source: str
    expires_at: datetime


@dataclass(frozen=True)
class ChatStats:
    total_processed: int
    last_order_code: int | None
    last_note_written: str | None
    last_status: str | None
    last_created_at: str | None


class BotStore:
    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chat_settings (
                    chat_id TEXT PRIMARY KEY,
                    organization_id TEXT NOT NULL,
                    organization_name TEXT NOT NULL,
                    timezone TEXT NOT NULL,
                    round_minutes INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    append_mode TEXT NOT NULL DEFAULT 'append',
                    updated_by TEXT,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS processed_messages (
                    message_id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    order_id INTEGER,
                    order_code INTEGER,
                    note_written TEXT,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_processed_chat_created
                    ON processed_messages (chat_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS pending_setup (
                    chat_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    org_id TEXT NOT NULL,
                    org_name TEXT NOT NULL,
                    auth_source TEXT,
                    expires_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS admin_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT,
                    user_id TEXT,
                    user_name TEXT,
                    auth_source TEXT,
                    action TEXT NOT NULL,
                    details TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(admin_audit)").fetchall()}
            if "auth_source" not in cols:
                conn.execute("ALTER TABLE admin_audit ADD COLUMN auth_source TEXT")

    def get_chat_settings(self, chat_id: str | int) -> ChatSettings | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM chat_settings WHERE chat_id = ?",
                (str(chat_id),),
            ).fetchone()
        if not row:
            return None
        return ChatSettings(
            chat_id=str(row["chat_id"]),
            organization_id=str(row["organization_id"]),
            organization_name=str(row["organization_name"]),
            timezone=str(row["timezone"]),
            round_minutes=int(row["round_minutes"]),
            enabled=bool(row["enabled"]),
            append_mode=str(row["append_mode"]),
            updated_by=row["updated_by"],
            updated_at=row["updated_at"],
        )

    def upsert_chat_settings(
        self,
        *,
        chat_id: str | int,
        organization_id: str,
        organization_name: str,
        tz_name: str,
        updated_by: str,
        round_minutes: int | None = None,
        enabled: bool | None = None,
    ) -> ChatSettings:
        existing = self.get_chat_settings(chat_id)
        final_round = round_minutes if round_minutes is not None else (existing.round_minutes if existing else 0)
        final_enabled = enabled if enabled is not None else (existing.enabled if existing else True)
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO chat_settings (
                    chat_id, organization_id, organization_name, timezone,
                    round_minutes, enabled, append_mode, updated_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'append', ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    organization_id = excluded.organization_id,
                    organization_name = excluded.organization_name,
                    timezone = excluded.timezone,
                    round_minutes = excluded.round_minutes,
                    enabled = excluded.enabled,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                (
                    str(chat_id),
                    organization_id,
                    organization_name,
                    tz_name,
                    int(final_round),
                    1 if final_enabled else 0,
                    updated_by,
                    now,
                ),
            )
        result = self.get_chat_settings(chat_id)
        assert result is not None
        return result

    def set_chat_enabled(self, chat_id: str | int, enabled: bool, updated_by: str) -> bool:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE chat_settings SET enabled = ?, updated_by = ?, updated_at = ? WHERE chat_id = ?",
                (1 if enabled else 0, updated_by, now, str(chat_id)),
            )
            return cur.rowcount > 0

    def set_chat_round_minutes(self, chat_id: str | int, round_minutes: int, updated_by: str) -> bool:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE chat_settings SET round_minutes = ?, updated_by = ?, updated_at = ? WHERE chat_id = ?",
                (int(round_minutes), updated_by, now, str(chat_id)),
            )
            return cur.rowcount > 0

    def delete_chat_settings(self, chat_id: str | int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM chat_settings WHERE chat_id = ?", (str(chat_id),))
            return cur.rowcount > 0

    def set_pending_setup(
        self,
        *,
        chat_id: str | int,
        user_id: str | int,
        org_id: str,
        org_name: str,
        auth_source: str,
        ttl_sec: int = 600,
        now: datetime | None = None,
    ) -> PendingSetup:
        base = now or datetime.now(timezone.utc)
        expires = base + timedelta(seconds=ttl_sec)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO pending_setup (chat_id, user_id, org_id, org_name, auth_source, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(chat_id), str(user_id), org_id, org_name, auth_source, expires.isoformat()),
            )
        return PendingSetup(str(chat_id), str(user_id), org_id, org_name, auth_source, expires)

    def get_pending_setup(self, chat_id: str | int, now: datetime | None = None) -> PendingSetup | None:
        """Return active pending setup; expired entries are deleted and None is returned."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM pending_setup WHERE chat_id = ?", (str(chat_id),)).fetchone()
        if not row:
            return None
        try:
            expires = datetime.fromisoformat(str(row["expires_at"]))
        except ValueError:
            self.delete_pending_setup(chat_id)
            return None
        if (now or datetime.now(timezone.utc)) >= expires:
            self.delete_pending_setup(chat_id)
            return None
        return PendingSetup(
            chat_id=str(row["chat_id"]),
            user_id=str(row["user_id"]),
            org_id=str(row["org_id"]),
            org_name=str(row["org_name"]),
            auth_source=str(row["auth_source"] or ""),
            expires_at=expires,
        )

    def delete_pending_setup(self, chat_id: str | int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM pending_setup WHERE chat_id = ?", (str(chat_id),))
            return cur.rowcount > 0

    def is_message_processed(self, message_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM processed_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        return row is not None

    def record_processed_message(
        self,
        *,
        message_id: str,
        chat_id: str | int,
        order_id: int | None,
        order_code: int | None,
        note_written: str | None,
        status: str,
    ) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO processed_messages (
                    message_id, chat_id, order_id, order_code, note_written, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (message_id, str(chat_id), order_id, order_code, note_written, status, now),
            )

    def get_chat_stats(self, chat_id: str | int) -> ChatStats:
        with self._connect() as conn:
            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM processed_messages WHERE chat_id = ?",
                (str(chat_id),),
            ).fetchone()
            last_row = conn.execute(
                """
                SELECT order_code, note_written, status, created_at
                FROM processed_messages
                WHERE chat_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (str(chat_id),),
            ).fetchone()
        return ChatStats(
            total_processed=int(count_row["cnt"]) if count_row else 0,
            last_order_code=last_row["order_code"] if last_row else None,
            last_note_written=last_row["note_written"] if last_row else None,
            last_status=last_row["status"] if last_row else None,
            last_created_at=last_row["created_at"] if last_row else None,
        )

    def log_admin_action(
        self,
        *,
        chat_id: str | int | None,
        user_id: str | int | None,
        user_name: str,
        auth_source: str,
        action: str,
        details: str = "",
    ) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO admin_audit (chat_id, user_id, user_name, auth_source, action, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(chat_id) if chat_id is not None else None,
                    str(user_id) if user_id is not None else None,
                    user_name,
                    auth_source,
                    action,
                    details,
                    now,
                ),
            )
