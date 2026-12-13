import asyncio
from datetime import date, datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from platonus_bot.academic_calendar import Mode
from platonus_bot.application import BotRuntime
from platonus_bot.exam_message import exam_content
from platonus_bot.models import Exam, WeekSchedule


class WeekModeTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.monday = date(2026, 12, 14)
        self.now = datetime(2026, 12, 16, 11, tzinfo=ZoneInfo("Asia/Almaty"))
        self.runtime = SimpleNamespace(
            _now=lambda: self.now,
            _require_owner=AsyncMock(return_value=True),
            academic_mode=lambda day: Mode.EXAMS,
            _typing=AsyncMock(),
            _reply=AsyncMock(),
            _schedule_lock=asyncio.Lock(),
            _week_with_backup=AsyncMock(return_value=WeekSchedule(self.monday, 15, {})),
            _with_schedule_source=lambda text, _, **kwargs: text,
            _exam_command=AsyncMock(),
        )

    async def test_session_and_break_do_not_query_lesson_schedule(self):
        await BotRuntime.week(self.runtime, None, None)
        self.runtime._week_with_backup.assert_not_awaited()
        days = self.runtime._exam_command.await_args.kwargs["exam_days"]
        self.assertEqual((days[0], days[-1]), (date(2026, 12, 14), date(2026, 12, 20)))

        self.runtime.academic_mode = lambda day: Mode.BREAK
        self.runtime._exam_command.reset_mock()
        await BotRuntime.week(self.runtime, None, None)
        self.runtime._week_with_backup.assert_not_awaited()
        self.runtime._exam_command.assert_not_awaited()
        self.assertIn("Каникулы", self.runtime._reply.await_args.args[1])

    async def test_mixed_week_renders_only_study_days_as_lessons(self):
        cutoff = date(2026, 12, 17)
        self.runtime.academic_mode = lambda day: Mode.STUDY if day < cutoff else Mode.EXAMS
        await BotRuntime.week(self.runtime, None, None)
        self.runtime._week_with_backup.assert_awaited_once()
        text = self.runtime._reply.await_args.args[1]
        self.assertIn("16 декабря", text)
        self.assertNotIn("17 декабря", text)
        self.assertEqual(self.runtime._exam_command.await_args.kwargs["exam_days"][0], cutoff)


class WeekExamMessageTests(TestCase):
    def test_filters_other_weeks_and_keeps_past_exams_in_selected_week(self):
        now = datetime(2026, 12, 16, 12, tzinfo=ZoneInfo("Asia/Almaty"))
        exams = [
            Exam("Первый", "2026-12-14", "10:00", "304"),
            Exam("Второй", "2026-12-17", "11:00", "305"),
            Exam("Чужая неделя", "2026-12-21", "11:00", "306"),
        ]
        for text in exam_content(exams, now, exam_days=(date(2026, 12, 14), date(2026, 12, 17))):
            self.assertIn("Экзамены на неделе", text)
            self.assertIn("Первый", text)
            self.assertIn("Второй", text)
            self.assertNotIn("Чужая неделя", text)
