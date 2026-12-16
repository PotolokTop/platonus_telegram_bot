import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from platonus_bot.academic_calendar import Mode
from platonus_bot.models import Exam
from platonus_bot.student_features import StudentFeaturesMixin


class CalendarExportModeTests(IsolatedAsyncioTestCase):
    async def test_export_next_week_uses_exam_schedule_and_vacation_sends_no_file(self):
        zone = ZoneInfo("Asia/Almaty")
        runtime = SimpleNamespace(
            _require_owner=AsyncMock(return_value=True),
            _now=lambda: datetime(2026, 12, 13, 20, tzinfo=zone),
            academic_mode=lambda day: Mode.EXAMS,
            _reply=AsyncMock(),
            _schedule_lock=asyncio.Lock(),
            _week_with_backup=AsyncMock(side_effect=AssertionError("Unexpected lesson query")),
            _exams_with_backup=AsyncMock(return_value=([
                Exam("Первый", "2026-12-14", "10:30–12:00", "Корпус 1"),
                Exam("Без времени", "2026-12-15", "", "Корпус 2"),
                Exam("Другая неделя", "2026-12-21", "09:00", "Корпус 3"),
            ], None)),
            config=SimpleNamespace(timezone=zone),
        )
        update = SimpleNamespace(effective_chat=SimpleNamespace(id=123))
        send = AsyncMock()
        context = SimpleNamespace(bot=SimpleNamespace(send_document=send), args=["next"])
        await StudentFeaturesMixin.export_calendar(runtime, update, context)
        content = send.await_args.kwargs["document"].getvalue()
        self.assertEqual(content.count(b"BEGIN:VEVENT"), 1)
        self.assertIn(b"DTSTART:20261214T053000Z", content)
        self.assertIn(b"DTEND:20261214T070000Z", content)
        self.assertIn(b"TRIGGER:-P1D", content)
        self.assertEqual(send.await_args.kwargs["filename"], "schedule_2026-12-14.ics")
        runtime._week_with_backup.assert_not_awaited()

        runtime.academic_mode = lambda day: Mode.BREAK
        runtime._exams_with_backup.reset_mock()
        send.reset_mock()
        await StudentFeaturesMixin.export_calendar(runtime, update, context)
        send.assert_not_awaited()
        runtime._exams_with_backup.assert_not_awaited()
        self.assertIn("Каникулы", runtime._reply.await_args.args[1])
