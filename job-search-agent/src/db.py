"""SQLite storage: what has been read, what the model found, your corrections, and drafts."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import Extraction, Item

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    extraction_json TEXT NOT NULL,
    last_message_id TEXT NOT NULL,
    last_message_date TEXT NOT NULL,
    last_message_from_me INTEGER NOT NULL,
    last_sender TEXT NOT NULL,
    notes_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_messages (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    processed_at TEXT NOT NULL
);
-- Your corrections. role = '' means "every role at this company".
-- The agent only ever reads this table; only the `set` command writes to it.
CREATE TABLE IF NOT EXISTS overrides (
    company TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (company, role)
);
CREATE TABLE IF NOT EXISTS drafts (
    thread_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class DB:
    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # --- processed messages -------------------------------------------------
    def is_processed(self, message_id: str) -> bool:
        row = self.conn.execute("SELECT 1 FROM processed_messages WHERE message_id = ?", (message_id,)).fetchone()
        return row is not None

    def mark_processed(self, thread_id: str, message_ids: list[str]) -> None:
        self.conn.executemany(
            "INSERT OR IGNORE INTO processed_messages (message_id, thread_id, processed_at) VALUES (?, ?, ?)",
            [(mid, thread_id, _now()) for mid in message_ids],
        )
        self.conn.commit()

    # --- thread results -----------------------------------------------------
    def save_item(self, item: Item, last_message_id: str) -> None:
        self.conn.execute(
            """INSERT INTO threads (thread_id, subject, extraction_json, last_message_id, last_message_date,
                   last_message_from_me, last_sender, notes_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(thread_id) DO UPDATE SET
                   subject=excluded.subject, extraction_json=excluded.extraction_json,
                   last_message_id=excluded.last_message_id, last_message_date=excluded.last_message_date,
                   last_message_from_me=excluded.last_message_from_me, last_sender=excluded.last_sender,
                   notes_json=excluded.notes_json, updated_at=excluded.updated_at""",
            (
                item.thread_id,
                item.subject,
                item.extraction.model_dump_json(),
                last_message_id,
                item.last_message_date.isoformat(),
                int(item.last_message_from_me),
                item.last_sender,
                json.dumps(item.notes),
                _now(),
            ),
        )
        self.conn.commit()

    def load_items(self) -> list[Item]:
        items = []
        for r in self.conn.execute("SELECT * FROM threads ORDER BY last_message_date DESC"):
            items.append(
                Item(
                    thread_id=r["thread_id"],
                    subject=r["subject"],
                    extraction=Extraction.model_validate_json(r["extraction_json"]),
                    last_message_date=datetime.fromisoformat(r["last_message_date"]),
                    last_message_from_me=bool(r["last_message_from_me"]),
                    last_sender=r["last_sender"],
                    notes=json.loads(r["notes_json"]),
                )
            )
        return items

    # --- your corrections ---------------------------------------------------
    def set_override(self, company: str, status: str, role: str = "") -> None:
        self.conn.execute(
            """INSERT INTO overrides (company, role, status, created_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(company, role) DO UPDATE SET status=excluded.status, created_at=excluded.created_at""",
            (company.strip().lower(), role.strip().lower(), status, _now()),
        )
        self.conn.commit()

    def clear_override(self, company: str, role: str = "") -> int:
        cur = self.conn.execute(
            "DELETE FROM overrides WHERE company = ? AND role = ?", (company.strip().lower(), role.strip().lower())
        )
        self.conn.commit()
        return cur.rowcount

    def get_override_info(self, company: str, role: str) -> tuple[str, datetime] | None:
        """(status, when you set it). A role-specific correction wins over a whole-company correction."""
        c, r = company.strip().lower(), role.strip().lower()
        sql = "SELECT status, created_at FROM overrides WHERE company = ? AND role = ?"
        row = self.conn.execute(sql, (c, r)).fetchone()
        if row is None:
            row = self.conn.execute(sql, (c, "")).fetchone()
        if row is None:
            return None
        return row["status"], datetime.fromisoformat(row["created_at"])

    def get_override(self, company: str, role: str) -> str | None:
        info = self.get_override_info(company, role)
        return info[0] if info else None

    def all_overrides(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM overrides ORDER BY company, role"))

    # --- drafts -------------------------------------------------------------
    def record_draft(self, thread_id: str, kind: str, path: str, when: datetime | None = None) -> None:
        self.conn.execute(
            "INSERT INTO drafts (thread_id, kind, path, created_at) VALUES (?, ?, ?, ?)",
            (thread_id, kind, path, (when or datetime.now(timezone.utc)).isoformat()),
        )
        self.conn.commit()

    def last_draft_time(self, thread_id: str, kind: str) -> datetime | None:
        row = self.conn.execute(
            "SELECT created_at FROM drafts WHERE thread_id = ? AND kind = ? ORDER BY created_at DESC LIMIT 1",
            (thread_id, kind),
        ).fetchone()
        return datetime.fromisoformat(row["created_at"]) if row else None

    # --- small key/value settings -----------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()
