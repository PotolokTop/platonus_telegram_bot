from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from .formatters import format_grade_changes, split_html
from .journal_columns import ADDITIONAL_MARK_LABEL, label_with_rating
from .models import GradeChange, GradeEntry


class Storage:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._connection:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=NORMAL")
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lesson_receipts (
                    chat_id INTEGER NOT NULL,
                    identity TEXT NOT NULL,
                    day TEXT NOT NULL,
                    PRIMARY KEY(chat_id, identity)
                );

                CREATE TABLE IF NOT EXISTS exam_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    text TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS grade_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    text TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS grade_snapshot (
                    entry_key TEXT PRIMARY KEY,
                    subject TEXT NOT NULL,
                    label TEXT NOT NULL,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

            self._migrate_grade_outbox()

    def _migrate_grade_outbox(self) -> None:
        self._connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in self._connection.execute("PRAGMA table_info(grade_outbox)")}
        if "chat_id" in columns:
            return
        self._connection.execute("ALTER TABLE grade_outbox RENAME TO grade_outbox_legacy")
        self._connection.execute("""
            CREATE TABLE grade_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                text TEXT NOT NULL
            )
        """)
        # Legacy messages belong to the owner, who may be configured outside SQLite.
        self._connection.execute("""
            INSERT INTO grade_outbox(id, chat_id, text)
            SELECT id, 0, text FROM grade_outbox_legacy
        """)
        self._connection.execute("DROP TABLE grade_outbox_legacy")

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO settings(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def delete_setting(self, key: str) -> None:
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM settings WHERE key = ?", (key,))

    def json_get(self, key):
        try:
            raw = self.get_setting(key)
            return json.loads(raw) if raw else None
        except (ValueError, TypeError):
            return None

    def json_set(self, key, value):
        self.set_setting(key, json.dumps(value, ensure_ascii=False))

    def store_exam_schedule(self, rows, period, checked_at, chat_id, changes):
        settings = [
            ("exam_schedule", json.dumps(rows, ensure_ascii=False)),
            ("last_exam_check", checked_at),
        ]
        if period:
            settings.append(("exam_schedule_period", period))
        with self._lock, self._connection:
            self._connection.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", settings)
            self._connection.execute("DELETE FROM settings WHERE key = 'last_exam_error'")
            if chat_id is not None:
                self._connection.executemany(
                    "INSERT INTO exam_outbox(chat_id, text) VALUES (?, ?)",
                    [(chat_id, text) for text in changes],
                )

    def pending_exam_notifications(self, chat_id):
        with self._lock:
            return [tuple(row) for row in self._connection.execute(
                "SELECT id, text FROM exam_outbox WHERE chat_id = ? ORDER BY id", (chat_id,)
            )]

    def mark_exam_notification_sent(self, notification_id):
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM exam_outbox WHERE id = ?", (notification_id,))

    def reminder_sent(self, chat_id, identity):
        with self._lock:
            return self._connection.execute(
                'SELECT 1 FROM lesson_receipts WHERE chat_id=? AND identity=?',
                (chat_id, identity)).fetchone() is not None

    def mark_reminder_sent(self, chat_id, identity, day):
        with self._lock, self._connection:
            self._connection.execute('INSERT OR IGNORE INTO lesson_receipts VALUES (?,?,?)',
                                     (chat_id, identity, day.isoformat()))

    def prune_reminders(self, before):
        with self._lock, self._connection:
            self._connection.execute('DELETE FROM lesson_receipts WHERE day < ?', (before.isoformat(),))

    def prune_day_cache(self, before):
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM settings WHERE key LIKE 'lesson_schedule:%' AND key < ?",
                                     ('lesson_schedule:' + before.isoformat(),))
            self._connection.execute(
                "DELETE FROM settings WHERE key LIKE 'schedule_day_live:%' AND key < ?",
                ('schedule_day_live:' + before.isoformat(),),
            )

    def get_owner_chat_id(self) -> int | None:
        raw = self.get_setting("owner_chat_id")
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    def bind_owner(self, chat_id: int) -> bool:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT value FROM settings WHERE key = 'owner_chat_id'"
            ).fetchone()
            if row and int(row["value"]) != chat_id:
                return False
            self._connection.execute(
                """
                INSERT INTO settings(key, value) VALUES ('owner_chat_id', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(chat_id),),
            )
        return True

    def compare_and_store_grades(
        self, entries: list[GradeEntry], *, chat_id: int | None = None, period: str | None = None
    ) -> tuple[bool, list[GradeChange]]:
        """Return (was_initialized, changes), then atomically replace snapshot."""

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connection:
            if period is not None and period != self.get_setting("grade_period"):
                self._connection.execute("DELETE FROM grade_snapshot")
                self._connection.execute("DELETE FROM settings WHERE key = 'grades_initialized'")
                self._connection.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES ('grade_period', ?)", (period,)
                )
            initialized_row = self._connection.execute(
                "SELECT value FROM settings WHERE key = 'grades_initialized'"
            ).fetchone()
            initialized = initialized_row is not None and initialized_row["value"] == "1"
            old_rows = self._connection.execute(
                "SELECT entry_key, subject, label, value FROM grade_snapshot"
            ).fetchall()
            old_values = {str(row["entry_key"]): str(row["value"]) for row in old_rows}

            seeded_additional_marks = self.get_setting("grade_additional_marks") == "1"
            changes: list[GradeChange] = []
            if initialized:
                for entry in entries:
                    old_value = old_values.get(entry.key)
                    if old_value is None and not seeded_additional_marks and entry.label.endswith(
                        f" · {ADDITIONAL_MARK_LABEL}"
                    ):
                        continue
                    if old_value != entry.value:
                        changes.append(GradeChange(entry=entry, old_value=old_value))

                if entries:
                    current_keys = {entry.key for entry in entries}
                    for row in old_rows:
                        if row["entry_key"] not in current_keys:
                            removed = GradeEntry(row["entry_key"], row["subject"], row["label"], row["value"])
                            changes.append(GradeChange(removed, removed.value, removed=True))
            if chat_id is not None and changes:
                self._connection.executemany(
                    "INSERT INTO grade_outbox(chat_id, text) VALUES (?, ?)",
                    [(chat_id, part) for part in split_html(format_grade_changes(changes))],
                )

            self._connection.execute(
                "INSERT OR REPLACE INTO settings VALUES ('grade_additional_marks', '1')"
            )
            self._connection.execute("DELETE FROM grade_snapshot")
            self._connection.executemany(
                """
                INSERT INTO grade_snapshot(entry_key, subject, label, value, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (entry.key, entry.subject, label_with_rating(entry.label, entry.rating_number), entry.value, now)
                    for entry in entries
                ],
            )
            self._connection.execute(
                """
                INSERT INTO settings(key, value) VALUES ('grades_initialized', '1')
                ON CONFLICT(key) DO UPDATE SET value = '1'
                """
            )
        return initialized, changes

    def pending_grade_notifications(self, chat_id: int, *, include_legacy: bool = False) -> list[tuple[int, str]]:
        with self._lock:
            return [tuple(row) for row in self._connection.execute(
                "SELECT id, text FROM grade_outbox WHERE chat_id IN (?, ?) ORDER BY id",
                (chat_id, 0 if include_legacy else chat_id),
            )]

    def mark_grade_notification_sent(self, notification_id: int) -> None:
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM grade_outbox WHERE id = ?", (notification_id,))

    def grade_snapshot_count(self) -> int:
        with self._lock:
            row = self._connection.execute(
                "SELECT COUNT(*) AS count FROM grade_snapshot"
            ).fetchone()
        return int(row["count"]) if row else 0

    def reset_grade_monitor(self) -> None:
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM grade_snapshot")
            self._connection.execute(
                "DELETE FROM settings WHERE key = 'grades_initialized'"
            )


def utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
