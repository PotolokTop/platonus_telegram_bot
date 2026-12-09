from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

import httpx

from platonus_bot.models import GradeEntry
from platonus_bot.platonus import (
    PlatonusClient,
    extract_grade_entries,
    parse_week_schedule,
)
from platonus_bot.storage import Storage


class ScheduleParserTests(unittest.TestCase):
    def test_parses_time_subject_tutor_and_room(self) -> None:
        payload = {
            "lessonHours": [
                {"number": 1, "start": "08:30:00", "finish": "09:20:00"}
            ],
            "timetable": {
                "days": {
                    "1": {
                        "lessons": {
                            "1": {
                                "lessons": [
                                    {
                                        "lessonID": 42,
                                        "number": 1,
                                        "subjectName": "Алгоритмы",
                                        "groupTypeShortName": "Лекция",
                                        "tutorName": "Иванов И.И.",
                                        "building": "Главный корпус",
                                        "auditory": "301",
                                        "empty": False,
                                    }
                                ]
                            }
                        }
                    }
                }
            },
        }
        result = parse_week_schedule(payload, 3, date(2026, 9, 7))
        lesson = result.days[1][0]
        self.assertEqual(lesson.start, "08:30")
        self.assertEqual(lesson.finish, "09:20")
        self.assertEqual(lesson.subject, "Алгоритмы")
        self.assertEqual(lesson.tutor, "Иванов И.И.")
        self.assertEqual(lesson.auditory, "301")


class GradeParserTests(unittest.TestCase):
    def test_extracts_summary_and_record_marks(self) -> None:
        payload = {
            "subjects": [
                {
                    "subjectID": 10,
                    "subjectName": "Математика",
                    "averageMark": 87.5,
                    "rating": 90,
                    "records": [
                        {
                            "recordID": 55,
                            "date": "02.09.2026",
                            "workTypeName": "Практика",
                            "mark": 95,
                        },
                        {
                            "recordID": 56,
                            "date": "03.09.2026",
                            "controlTypeName": "СРО",
                            "value": 88,
                        }
                    ],
                }
            ]
        }
        entries = extract_grade_entries(payload, 2026, 1)
        values = {(entry.subject, entry.label, entry.value) for entry in entries}
        self.assertIn(("Математика", "Средняя текущая", "87.5"), values)
        self.assertIn(("Математика", "Рейтинг", "90"), values)
        self.assertIn(
            ("Математика", "02.09.2026 · Практика: Оценка", "95"), values
        )
        self.assertIn(
            ("Математика", "03.09.2026 · СРО: Оценка", "88"), values
        )


class StorageTests(unittest.TestCase):
    def test_first_snapshot_is_silent_then_change_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            storage = Storage(Path(folder) / "state.sqlite3")
            first = GradeEntry("key", "Физика", "Оценка", "80")
            initialized, changes = storage.compare_and_store_grades([first])
            self.assertFalse(initialized)
            self.assertEqual(changes, [])

            second = GradeEntry("key", "Физика", "Оценка", "90")
            initialized, changes = storage.compare_and_store_grades([second])
            self.assertTrue(initialized)
            self.assertEqual(len(changes), 1)
            self.assertEqual(changes[0].old_value, "80")
            self.assertEqual(changes[0].entry.value, "90")
            storage.close()


class ClientFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_headers_and_next_week_calculation(self) -> None:
        calculated_body: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calculated_body
            if request.url.path == "/rest/api/login":
                return httpx.Response(
                    200,
                    json={
                        "login_status": "success",
                        "auth_token": "test-token",
                        "sid": "test-sid",
                    },
                )
            self.assertEqual(request.headers.get("token"), "test-token")
            self.assertEqual(request.headers.get("sid"), "test-sid")
            if request.url.path.endswith("/student/initial/0/ru"):
                return httpx.Response(
                    200,
                    json={
                        "selectedStudyYear": 2026,
                        "selectedTerm": 1,
                        "selectedWeek": 3,
                        "lessonHours": [],
                    },
                )
            if request.url.path.endswith("/student/calculate/0/ru"):
                calculated_body = __import__("json").loads(request.content)
                return httpx.Response(200, json={"timetable": {"days": {}}})
            return httpx.Response(404)

        client = PlatonusClient(
            "https://platonus.example",
            "student",
            "secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            result = await client.get_day_schedule(
                date(2026, 9, 7), today=date(2026, 9, 6)
            )
        finally:
            await client.close()

        self.assertEqual(result.week_number, 4)
        self.assertEqual(calculated_body["week"], 4)
        self.assertEqual(calculated_body["studyYear"], 2026)
        self.assertEqual(calculated_body["term"], 1)


if __name__ == "__main__":
    unittest.main()
