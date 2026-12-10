from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from platonus_bot.application import BotRuntime
from platonus_bot.config import Config
from platonus_bot.formatters import split_html
from platonus_bot.models import DaySchedule, Exam, GradeEntry
from platonus_bot.platonus import PlatonusError


class DevRegressionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        cfg = Config("https://example.invalid", "demo", "demo", "123:TEST", 123, None,
                     "Asia/Almaty", 60, "ru", 1, Path(directory.name) / "test.db", 30, True)
        self.runtime = BotRuntime(cfg)
        self.addAsyncCleanup(self.runtime.platonus.close)
        self.addCleanup(self.runtime.storage.close)
        self.now = datetime(2026, 12, 8, 9, tzinfo=ZoneInfo("Asia/Almaty"))
        self.runtime._now = lambda: self.now
        self.context = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()), user_data={})

    async def test_help_falls_back_to_text_and_keeps_shortcuts(self):
        from telegram.error import BadRequest

        runtime = self.runtime
        update = SimpleNamespace(effective_chat=SimpleNamespace(id=123, type="private"))
        self.context.bot.do_api_request = AsyncMock(side_effect=BadRequest("Rich not available"))
        runtime._reply = AsyncMock()
        await runtime.help(update, self.context)

        request = self.context.bot.do_api_request.await_args.kwargs["api_kwargs"]
        self.assertIn("<details><summary>Оценки</summary>", request["rich_message"]["html"])
        self.assertNotIn("Mini App", request["rich_message"]["html"])
        self.assertEqual(len(request["reply_markup"].inline_keyboard), 2)
        self.assertIn("/grades", runtime._reply.await_args.args[1])
        self.assertIs(request["reply_markup"], runtime._reply.await_args.kwargs["reply_markup"])

    async def test_exam_cancellation_replaces_copy(self):
        r = self.runtime
        tomorrow = str(self.now.date() + timedelta(days=1))
        r.platonus.get_exams = AsyncMock(side_effect=[
            [Exam("Математика", tomorrow, "09:00", "101")], [], PlatonusError("offline"),
        ])
        self.assertTrue(await r._exams_with_backup())
        self.assertEqual(await r._exams_with_backup(), [])
        self.assertEqual(await r._exams_with_backup(), [])

    async def test_failed_exam_delivery_does_not_block_next(self):
        r = self.runtime
        tomorrow = str(self.now.date() + timedelta(days=1))
        r.platonus.get_exams = AsyncMock(return_value=[
            Exam("А", tomorrow, "09:00 - 10:00", "101"),
            Exam("Б", tomorrow, "09:00", "102"),
        ])
        r._send = AsyncMock(side_effect=[RuntimeError("telegram"), None, None])
        with self.assertLogs("platonus_bot.semester", level="ERROR"):
            await r.scheduled_exams(self.context)
        await r.scheduled_exams(self.context)
        await r.scheduled_exams(self.context)
        self.assertEqual(r._send.await_count, 3)

    async def test_exam_change_is_retried_and_not_repeated(self):
        r = self.runtime
        r.platonus.last_exam_period = ("2026", "1")
        date = str(self.now.date() + timedelta(days=3))
        original = Exam("Математика", date, "09:00 - 10:00", "101", exam_id="42")
        moved = Exam("Математика", date, "11:00 - 12:00", "102", exam_id="42")
        r.platonus.get_exams = AsyncMock(return_value=[original])
        r._send = AsyncMock()
        await r.scheduled_exams(self.context)
        r._send.assert_not_awaited()
        r.platonus.get_exams.return_value = [moved]
        r._send.side_effect = [RuntimeError("telegram"), None, None]
        with self.assertLogs("platonus_bot.semester", level="ERROR"):
            await r.scheduled_exams(self.context)
        self.assertEqual(len(r.storage.pending_exam_notifications(123)), 1)
        await r.scheduled_exams(self.context)
        self.assertIn("11:00", r._send.await_args.args[2])
        self.assertEqual(r.storage.pending_exam_notifications(123), [])
        await r.scheduled_exams(self.context)
        self.assertEqual(r._send.await_count, 2)
        r.platonus.get_exams.return_value = []
        await r.scheduled_exams(self.context)
        self.assertIn("снят с расписания", r._send.await_args.args[2])

    async def test_exam_semester_rollover_does_not_report_cancellation(self):
        r = self.runtime
        date = str(self.now.date() + timedelta(days=3))
        r.platonus.last_exam_period = ("2026", "1")
        r.platonus.get_exams = AsyncMock(return_value=[Exam("А", date, "09:00", "101")])
        await r._exams_with_backup()
        r.platonus.last_exam_period = ("2026", "2")
        r.platonus.get_exams.return_value = []
        await r._exams_with_backup()
        self.assertEqual(r.storage.pending_exam_notifications(123), [])

    async def test_cancelled_day_persists_after_outage(self):
        r = self.runtime
        day = self.now.date()
        r.platonus.get_day_schedule = AsyncMock(side_effect=[
            DaySchedule(day, 15, ()), PlatonusError("offline"),
        ])
        self.assertFalse((await r._day_with_backup(day)).lessons)
        self.assertFalse((await r._day_with_backup(day)).lessons)
        self.assertEqual(r.storage.get_setting("schedule_source"), "backup")
        self.assertEqual(r.storage.get_setting("last_schedule_check"), self.now.isoformat())

    async def test_backup_label_uses_the_dates_in_the_served_copy(self):
        r = self.runtime
        target = self.now.date()
        monday = target - timedelta(days=target.weekday())
        original = self.now - timedelta(days=2)
        newer_day = self.now - timedelta(days=1)
        r.storage.json_set("semester_schedule", {
            "updated": self.now.isoformat(),
            "weeks": {monday.isoformat(): {
                "number": 15,
                "at": original.isoformat(),
                "days": {},
            }},
        })
        r.storage.set_setting("last_schedule_check", self.now.isoformat())
        r.storage.json_set(f"schedule_day_live:{target}", {
            "at": newer_day.isoformat(), "number": 15, "lessons": [],
        })
        r.platonus.get_day_schedule = AsyncMock(side_effect=PlatonusError("offline"))
        r.platonus.get_week_schedule = AsyncMock(side_effect=PlatonusError("offline"))
        day = await r._day_with_backup(target)
        week = await r._week_with_backup(target)
        self.assertEqual(day.backup_at, newer_day.isoformat())
        self.assertEqual(week.backup_at, original.isoformat())
        self.assertIn("07.12", r._with_schedule_source("День", day.backup_at))
        self.assertIn("06.12", r._with_schedule_source("Неделя", week.backup_at, week=True))

    async def test_legacy_backup_preserves_its_timestamp(self):
        r = self.runtime
        target = self.now.date()
        monday = target - timedelta(days=target.weekday())
        legacy = (self.now - timedelta(days=4)).isoformat()
        r.storage.json_set("semester_schedule", {
            "updated": legacy, "weeks": {monday.isoformat(): {"number": 15, "days": {}}},
        })
        r.platonus.get_day_schedule = AsyncMock(side_effect=PlatonusError("offline"))
        self.assertEqual((await r._day_with_backup(target)).backup_at, legacy)

    async def test_outbox_survives_delivery_failure_and_partial_journal(self):
        r = self.runtime
        r.platonus.last_academic_period = ("2026", "1")
        r.platonus.get_grades = AsyncMock(return_value=[GradeEntry("id", "Математика", "РК 1", "90")])
        await r._check_grades()
        r.platonus.get_grades.return_value = [GradeEntry("id", "Математика", "РК 1", "95")]
        r._send = AsyncMock(side_effect=[RuntimeError("telegram"), None])
        with self.assertLogs("platonus_bot.application", level="ERROR"):
            await r.scheduled_grade_check(self.context)
        self.assertEqual(len(r.storage.pending_grade_notifications(123)), 1)
        r.platonus.grade_history_complete = False
        r.platonus.get_grades.return_value = []
        await r.scheduled_grade_check(self.context)
        self.assertEqual(r.storage.pending_grade_notifications(123), [])
        self.assertEqual(r.storage.grade_snapshot_count(), 1)
        self.assertIn("95", r._send.await_args.args[2])

    async def test_no_binding_without_owner_or_code(self):
        r = self.runtime
        r.config = Config(r.config.platonus_base_url, "demo", "demo", "123:TEST", None, None,
                          "Asia/Almaty", 60, "ru", 1, r.config.database_path, 30, True)
        r.storage.delete_setting("owner_chat_id")
        r._reply = AsyncMock()
        update = SimpleNamespace(effective_chat=SimpleNamespace(id=999, type="private"))
        await r.start(update, self.context)
        self.assertIsNone(r.owner_chat_id())
        self.assertIn("OWNER_CHAT_ID", r._reply.await_args.args[1])

    async def test_bad_account_and_stale_button(self):
        path = self.runtime.config.database_path.parent / "students.json"
        path.write_text('[{}, {"name":"B","login":"demo_b","password":"fake"}]')
        r = self.runtime
        r._reply = AsyncMock()
        with patch.dict("os.environ", {"STUDENT_ACCOUNTS_PATH": str(path)}):
            with self.assertLogs("platonus_bot.grade_views", level="WARNING"):
                accounts = r._grade_accounts()
                key = next(key for key in accounts if key != "main")
                self.context.user_data[f"grades:{key}"] = ("new", "B", {}, ("2026", "1"), True)
                await r._grade_subject(None, self.context, key, "old", "0")
        self.assertIn("устарела", r._reply.await_args.args[1])

    async def test_overlong_html_preserves_content(self):
        chunks = split_html("<b>" + "X &amp; " * 800 + "</b>")
        self.assertTrue(all(len(chunk) <= 3900 for chunk in chunks))
        self.assertEqual("".join(chunks), "X &amp; " * 800)
