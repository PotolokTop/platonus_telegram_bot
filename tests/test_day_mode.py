from datetime import date, datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from platonus_bot.academic_calendar import AcademicCalendar, Mode, Period
from platonus_bot.application import BotRuntime
from platonus_bot.exam_message import exam_content
from platonus_bot.models import Exam


class DayModeTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.start = date(2026, 12, 14)
        self.break_start = date(2027, 1, 4)
        calendar = AcademicCalendar((
            Period(date(2026, 9, 1), self.start, Mode.STUDY),
            Period(self.start, self.break_start, Mode.EXAMS),
            Period(self.break_start, date(2027, 1, 25), Mode.BREAK),
        ))
        self.runtime = SimpleNamespace(
            _require_owner=AsyncMock(return_value=True),
            _now=lambda: datetime(2026, 12, 13, 10, tzinfo=ZoneInfo("Asia/Almaty")),
            academic_mode=calendar.mode_on,
            _typing=AsyncMock(),
            _reply=AsyncMock(),
            _exam_command=AsyncMock(),
        )

        async def schedule_handler(*args):
            await BotRuntime._day_command(self.runtime, *args)

        self.runtime._day_command = schedule_handler

    async def test_tomorrow_routes_to_exams_based_on_requested_date(self):
        await BotRuntime.tomorrow(self.runtime, None, None)
        self.runtime._exam_command.assert_awaited_once_with(None, None, target=self.start)
        self.runtime._typing.assert_not_awaited()
        self.runtime._reply.assert_not_awaited()

    async def test_tomorrow_returns_vacation_notice_without_fetching_platonus(self):
        self.runtime._now = lambda: datetime(2027, 1, 3, 10, tzinfo=ZoneInfo("Asia/Almaty"))
        await BotRuntime.tomorrow(self.runtime, None, None)
        self.assertIn("Завтра · 4 января", self.runtime._reply.await_args.args[1])
        self.assertIn("Каникулы. Пар нет.", self.runtime._reply.await_args.args[1])
        self.runtime._exam_command.assert_not_awaited()
        self.runtime._typing.assert_not_awaited()


class DayExamMessageTests(TestCase):
    def test_shows_only_exams_on_the_requested_day(self):
        now = datetime(2026, 12, 13, 10, tzinfo=ZoneInfo("Asia/Almaty"))
        exams = [Exam("Другой день", "2026-12-15", "10:00", ""),
                 Exam("Базы данных", "2026-12-14", "09:00", "Корпус 1 · 304")]
        for message in exam_content(exams, now, target=date(2026, 12, 14)):
            self.assertIn("Экзамены · 14 декабря", message)
            self.assertIn("Базы данных", message)
            self.assertIn("Корпус 1 · 304", message)
            self.assertNotIn("Другой день", message)
        self.assertIn("На этот день экзаменов в расписании нет.",
                      exam_content(exams, now, target=date(2026, 12, 16))[0])


class NextEventTests(IsolatedAsyncioTestCase):
    async def test_next_reaches_session_without_reading_lesson_schedule(self):
        from platonus_bot.student_features import StudentFeaturesMixin

        today = date(2026, 12, 13)
        runtime = SimpleNamespace(
            _require_owner=AsyncMock(return_value=True),
            _now=lambda: datetime(2026, 12, 13, 10, tzinfo=ZoneInfo("Asia/Almaty")),
            academic_mode=lambda day: Mode.STUDY if day == today else Mode.EXAMS,
            _feature_day=AsyncMock(),
            _typing=AsyncMock(),
            _reply=AsyncMock(),
            _exam_command=AsyncMock(),
        )
        await StudentFeaturesMixin.next_lesson(runtime, None, None)
        runtime._feature_day.assert_not_awaited()
        runtime._exam_command.assert_awaited_once_with(None, None, nearest=True)

        runtime.academic_mode = lambda day: Mode.BREAK
        runtime._exam_command.reset_mock()
        await StudentFeaturesMixin.next_lesson(runtime, None, None)
        runtime._feature_day.assert_not_awaited()
        runtime._exam_command.assert_not_awaited()
        self.assertIn("Каникулы", runtime._reply.await_args.args[1])

    async def test_next_exam_excludes_earlier_and_later_exams(self):
        now = datetime(2026, 12, 14, 10, tzinfo=ZoneInfo("Asia/Almaty"))
        exams = [Exam("Прошедший", "2026-12-14", "09:00", ""),
                 Exam("Следующий", "2026-12-14", "11:00", ""),
                 Exam("Поздний", "2026-12-15", "09:00", "")]
        for text in exam_content(exams, now, nearest=True):
            self.assertIn("Следующий", text)
            self.assertNotIn("Прошедший", text)
            self.assertNotIn("Поздний", text)


class HelpModeTests(TestCase):
    def test_explains_calendar_only_when_configured(self):
        from platonus_bot.help_message import help_content, help_keyboard

        base = dict(mini_app=True, extra_materials=False, exam_changes=True)
        for message in help_content(**base, calendar=True, shared_accounts=True):
            self.assertIn("дневные кнопки показывают экзамены", message)
            self.assertIn("управлять приглашениями", message)
        for message in help_content(**base):
            self.assertNotIn("дневные кнопки показывают экзамены", message)
            self.assertNotIn("управлять приглашениями", message)
        self.assertEqual(help_keyboard().inline_keyboard[0][1].callback_data, "nav:exams")
