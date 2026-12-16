import sqlite3
import tempfile
import unittest
from pathlib import Path

from platonus_bot.models import GradeEntry
from platonus_bot.storage import Storage


class GradeMigrationTest(unittest.TestCase):
    def test_owner_queue_survives_upgrade_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bot.db"
            db = sqlite3.connect(path)
            with db:
                db.execute("CREATE TABLE grade_outbox(id INTEGER PRIMARY KEY, text TEXT, created_at TEXT NOT NULL)")
                db.execute("INSERT INTO grade_outbox VALUES (7, 'pending', 'old')")
            db.close()
            store = Storage(path)
            try:
                base = [GradeEntry("rk", "Math", "РК1", "90")]
                store.compare_and_store_grades(base, chat_id=123)
                exam = base + [GradeEntry("exam", "Math", "Экзамен", "95")]
                store.compare_and_store_grades(exam, chat_id=123)
                store.compare_and_store_grades(exam + [GradeEntry("total", "Math", "Итого", "92")], chat_id=123)
            finally:
                store.close()
            store = Storage(path)
            try:
                self.assertEqual(store.pending_grade_notifications(456), [])
                rows = store.pending_grade_notifications(123, include_legacy=True)
                self.assertEqual(len(rows), 3)
                self.assertEqual(rows[0], (7, "pending"))
                self.assertIn("Экзамен", rows[1][1])
                self.assertIn("Итоговая оценка", rows[2][1])
                for key, _ in rows:
                    store.mark_grade_notification_sent(key)
                self.assertFalse(store.pending_grade_notifications(123, include_legacy=True))
            finally:
                store.close()
